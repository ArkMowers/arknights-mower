//! The Worker and offline CLI consume the same plan and settings snapshot.
use crate::{
    catalog::GameData,
    engine::{Detail, Simulation},
    plan::Plan,
};
use serde_json::Value;
use std::sync::Arc;

#[cfg(test)]
mod tests;

pub struct Engine {
    game: Arc<GameData>,
}

/// A complete report. Positions, numeric columns, tracks and ledger rows
/// stay in native storage. Serialize this type or call `into_value` for the
/// complete response, including fields represented by placeholders in metadata.
#[derive(Default)]
pub struct Recorded {
    pub metadata: Value,
    pub columns: crate::engine::record::Columns,
    pub production: crate::production::ProductionLog,
    pub timeline: crate::display::Timeline,
}
impl Recorded {
    pub fn into_value(mut self) -> Value {
        if self.metadata.get("timelineData").is_some() {
            self.metadata["timelineData"] = self.timeline.into_value();
        }
        if self.metadata["simulationReport"]["production"].is_object() {
            self.production
                .attach(&mut self.metadata["simulationReport"]["production"]);
        }
        if self.metadata["simulationReport"]["compactSegments"].is_object() {
            self.columns
                .attach(&mut self.metadata["simulationReport"]["compactSegments"]);
        }
        self.metadata
    }
    pub(crate) fn packet_metadata(&self) -> impl serde::Serialize + '_ {
        ReportView {
            data: self,
            node: &self.metadata,
            part: Part::Root,
            packed: true,
        }
    }
}

// Insert the numeric slices only as the serializer reaches the interval
// record. A month of moods need not become millions of temporary Values.
impl serde::Serialize for Recorded {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        ReportView {
            data: self,
            node: &self.metadata,
            part: Part::Root,
            packed: false,
        }
        .serialize(serializer)
    }
}

#[derive(Clone, Copy)]
enum Part {
    Root,
    Report,
    Production,
    Ledger,
    Segments,
}

#[derive(Clone, Copy)]
struct ReportView<'a> {
    node: &'a Value,
    part: Part,
    data: &'a Recorded,
    packed: bool,
}
impl serde::Serialize for ReportView<'_> {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        use serde::ser::SerializeMap;
        let Some(node) = self.node.as_object() else {
            return self.node.serialize(serializer);
        };
        let columns = matches!(self.part, Part::Segments) && !self.packed;
        let mut out = serializer.serialize_map(Some(node.len() + if columns { 5 } else { 0 }))?;
        let log = &self.data.production;
        for (key, value) in node {
            let nested = |part| ReportView {
                node: value,
                part,
                ..*self
            };
            match (self.part, key.as_str()) {
                (Part::Root, "simulationReport") => {
                    out.serialize_entry(key, &nested(Part::Report))?
                }
                (Part::Root, "timelineData") if self.packed => {
                    out.serialize_entry(key, &self.data.timeline.packed())?
                }
                (Part::Root, "timelineData") => out.serialize_entry(key, &self.data.timeline)?,
                (Part::Report, "compactSegments") => {
                    out.serialize_entry(key, &nested(Part::Segments))?
                }
                (Part::Segments, "positions") => match &self.data.columns.positions {
                    Some(table) if self.packed => out.serialize_entry(key, &table.packed())?,
                    Some(table) => out.serialize_entry(key, table)?,
                    None => out.serialize_entry(key, value)?,
                },
                (Part::Report, "production") => {
                    out.serialize_entry(key, &nested(Part::Production))?
                }
                (Part::Production, "events") if self.packed => {
                    out.serialize_entry(key, &log.events_packed())?
                }
                (Part::Ledger, "entries") if self.packed => {
                    out.serialize_entry(key, &log.transaction_range())?
                }
                (Part::Ledger, "appliedReasons") if self.packed => {
                    out.serialize_entry(key, &log.transaction_labels())?
                }
                (Part::Production, "events") => out.serialize_entry(key, &log.events())?,
                (Part::Production, "ledger") => out.serialize_entry(key, &nested(Part::Ledger))?,
                (Part::Ledger, "entries") => out.serialize_entry(key, &log.entries())?,
                (Part::Ledger, "appliedReasons") => {
                    out.serialize_entry(key, &log.applied_reasons())?
                }
                _ => out.serialize_entry(key, value)?,
            }
        }
        if columns {
            let data = &self.data.columns;
            out.serialize_entry("times", &data.times)?;
            out.serialize_entry("indexes", &data.indexes)?;
            out.serialize_entry("widths", &data.widths)?;
            out.serialize_entry("moods", &data.mood_values())?;
            out.serialize_entry("efficiency", &data.efficiency)?;
        }
        out.end()
    }
}

impl Engine {
    /// An empty slice selects the catalog bundled with this build.
    pub fn load_game_data(bytes: &[u8]) -> Result<Self, String> {
        let game = if bytes.is_empty() {
            GameData::bundled()?
        } else {
            GameData::load(bytes)?
        };
        Ok(Self {
            game: Arc::new(game),
        })
    }

    pub fn compile(&self, document: Value, settings: Value) -> Result<Arc<Plan>, String> {
        Plan::compile(self.game.clone(), document, settings).map(Arc::new)
    }

    pub fn read_plan(&self, bytes: &[u8]) -> Result<Arc<Plan>, String> {
        #[derive(serde::Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Request {
            plan: Value,
            settings: Value,
        }
        let request: Request =
            serde_json::from_slice(bytes).map_err(|error| format!("无效的演算请求：{error}"))?;
        self.compile(request.plan, request.settings)
    }

    pub fn simulate(&self, plan: Arc<Plan>, detail: Detail) -> Result<Recorded, String> {
        let mut sim = Simulation::new(plan, detail)?;
        if let Err(problem) = sim.run() {
            return Ok(Recorded {
                metadata: sim.incomplete(Some(&problem)),
                ..Default::default()
            });
        }
        sim.recorded()
    }
}
