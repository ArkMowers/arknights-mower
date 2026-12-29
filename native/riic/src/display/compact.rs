//! Read the flat columns emitted by engine::Record without expanding them
//! into one collection of named entries per sample.
use super::{rows, string};
use crate::{engine::record::Columns, model::*};
use indexmap::IndexMap;
use serde_json::Value;

const INVALID: &str = "排班时间段数据不完整";

fn array<'a>(v: &'a Value, key: &str) -> Result<&'a [Value], String> {
    Ok(v[key].as_array().ok_or(INVALID)?)
}

#[derive(Clone, Copy)]
pub struct Location {
    pub slot: Slot,
    pub bed: bool,
}
impl Location {
    const IDLE: Self = Self {
        slot: NONE,
        bed: false,
    };
}

pub struct Placement {
    pub occupants: [usize; SLOTS],
    pub locations: Vec<Location>,
    pub working: Vec<usize>,
}

pub struct RosterEntry<'a> {
    pub stats: Option<&'a Value>,
    pub column: usize,
}

pub struct Samples<'a> {
    pub roster: IndexMap<&'a str, RosterEntry<'a>>,
    pub rooms: Vec<Room>,
    pub seen: [bool; SLOTS],
    placements: Vec<Placement>,
    data: &'a Columns,
    columns: usize,
}

pub struct Sample<'a> {
    pub start: f64,
    pub end: f64,
    pub placement: &'a Placement,
    pub moods: &'a [f64],
    pub efficiency: [Option<f64>; ROOMS],
}

impl<'a> Samples<'a> {
    pub fn read(report: &'a Value, data: &'a Columns) -> Result<Self, String> {
        let compact = &report["compactSegments"];
        let rooms = array(compact, "rooms")?
            .iter()
            .map(|id| id.as_str().and_then(room_id).ok_or(INVALID))
            .collect::<Result<Vec<_>, _>>()?;
        if data.times.len() != 2 * data.indexes.len()
            || data.widths.len() != data.indexes.len()
            || data.efficiency.len() != rooms.len() * data.indexes.len()
        {
            return Err(INVALID.into());
        }
        let mut roster = IndexMap::new();
        for stats in rows(report, "operators") {
            roster.insert(
                string(stats, "operatorId"),
                RosterEntry {
                    stats: Some(stats),
                    column: NONE,
                },
            );
        }
        let mut seen = [false; SLOTS];
        let mut ordinal = [NONE; crate::arrangement::OpSet::LIMIT];
        let total = match data.positions.as_ref() {
            Some(t) => t.len(),
            None => array(compact, "positions")?.len(),
        };
        let mut placements = Vec::with_capacity(total);
        for index in 0..total {
            let mut occupants = [NONE; SLOTS];
            let mut locations = vec![Location::IDLE; roster.len()];
            let mut put = |s: Slot, bed: bool, id: &'a str, n: Op| {
                seen[s] = true;
                if id.is_empty() {
                    return;
                }
                let i = if n != NONE && ordinal[n] != NONE {
                    ordinal[n]
                } else {
                    let i = roster.get_index_of(id).unwrap_or_else(|| {
                        locations.push(Location::IDLE);
                        roster
                            .insert_full(
                                id,
                                RosterEntry {
                                    stats: None,
                                    column: NONE,
                                },
                            )
                            .0
                    });
                    if n != NONE {
                        ordinal[n] = i;
                    }
                    i
                };
                // Work takes precedence over beds. A dorm keeper occupies a regular slot.
                if locations[i].slot == NONE {
                    locations[i] = Location { slot: s, bed };
                }
                if occupants[s] == NONE && (!bed || dorm(room(s))) {
                    occupants[s] = i;
                }
            };
            if let Some(layouts) = &data.positions {
                for (s, bed, id, n) in layouts.placement(index) {
                    put(s, bed, id, n);
                }
            } else {
                let position = &compact["positions"][index];
                for (cells, bed) in [(&position[0], false), (&position[1], true)] {
                    for (k, v) in cells.as_object().ok_or(INVALID)? {
                        put(
                            slot_id(k).ok_or(INVALID)?,
                            bed,
                            v.as_str().unwrap_or_default(),
                            NONE,
                        )
                    }
                }
            }
            // Time weighting must still visit every sample in order. The
            // working set itself changes only with physical placement.
            let working = locations
                .iter()
                .enumerate()
                .filter_map(|(i, location)| {
                    (location.slot != NONE && !location.bed && !dorm(room(location.slot)))
                        .then_some(i)
                })
                .collect();
            placements.push(Placement {
                occupants,
                locations,
                working,
            });
        }
        for p in &mut placements {
            p.locations.resize(roster.len(), Location::IDLE)
        }
        let operators = array(compact, "operators")?;
        for (column, id) in operators.iter().enumerate() {
            if let Some(entry) = roster.get_mut(id.as_str().ok_or(INVALID)?) {
                entry.column = column;
            }
        }
        Ok(Self {
            roster,
            rooms,
            seen,
            placements,
            data,
            columns: operators.len(),
        })
    }

    /// The observed operator set can grow during a run. Width is specific to
    /// each interval, so earlier rows must never read a later recruit's mood.
    pub fn visit<'s>(&'s self, mut visit: impl FnMut(Sample<'s>)) -> Result<(), String> {
        let mut blocks = self.data.moods.iter().filter(|block| !block.is_empty());
        let mut moods: &[f64] = &[];
        for (i, &index) in self.data.indexes.iter().enumerate() {
            let position = index as usize;
            let placement = self.placements.get(position).ok_or(INVALID)?;
            let start = self.data.times[2 * i];
            let end = self.data.times[2 * i + 1];
            let n = self.data.widths[i] as usize;
            if moods.is_empty() && n > 0 {
                moods = blocks.next().ok_or(INVALID)?;
            }
            if n > self.columns || n > moods.len() {
                return Err(INVALID.into());
            }
            let (current, next) = moods.split_at(n);
            moods = next;
            let mut efficiency = [None; ROOMS];
            for (j, &r) in self.rooms.iter().enumerate() {
                efficiency[r] = Some(self.data.efficiency[i * self.rooms.len() + j])
            }
            visit(Sample {
                start,
                end,
                placement,
                moods: current,
                efficiency,
            });
        }
        if !moods.is_empty() || blocks.next().is_some() {
            return Err(INVALID.into());
        }
        Ok(())
    }
}
