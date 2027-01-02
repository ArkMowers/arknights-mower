//! Serialize directly to a writer or serde_json::Value. The same borrowed
//! views define both outputs, including omission of unavailable measurements.
use super::*;
use serde::{Serializer, ser::SerializeStruct};

// Operator and facility tracks can give the same physical slot a different
// display index. Keep the override in the key, along with actual bed status.
type Key = (usize, Slot, bool, Option<usize>);
type Template<'a> = (
    &'a str,
    &'a str,
    &'a str,
    &'static str,
    &'a str,
    RoomType,
    usize,
    &'a str,
    bool,
);
type Templates<'a> = indexmap::IndexMap<Key, Template<'a>>;
fn key(t: &Span, slot: Option<usize>) -> Key {
    (t.worker, t.slot, t.bed, slot)
}

impl Serialize for Timeline {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        self.write(s, None)
    }
}

struct Packed<'a>(&'a Timeline);
impl Serialize for Packed<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let mut templates = Templates::new();
        let tracks = self
            .0
            .facilities
            .iter()
            .flat_map(|f| &f.slots)
            .map(|r| (&r.spans, Some(r.index)))
            .chain(self.0.operators.iter().map(|op| (&op.spans, None)));
        for (t, i) in tracks {
            for span in &t.0 {
                templates.entry(key(span, i)).or_insert_with(|| {
                    let r = self.0.dict.row(span, i);
                    (
                        r.operator_id,
                        r.operator_name,
                        r.avatar_url,
                        r.room_id,
                        r.room_name,
                        r.room_type,
                        r.slot_index,
                        r.slot_key,
                        r.is_dormitory,
                    )
                });
            }
        }
        self.0.write(s, Some(&templates))
    }
}
impl Timeline {
    pub(crate) fn packed(&self) -> impl Serialize + '_ {
        Packed(self)
    }
    fn write<S: Serializer>(
        &self,
        s: S,
        templates: Option<&Templates<'_>>,
    ) -> Result<S::Ok, S::Error> {
        let mut out = s.serialize_struct("Timeline", 6 + usize::from(templates.is_some()))?;
        if let Some(t) = templates {
            out.serialize_field("intervalTemplates", &t.values().collect::<Vec<_>>())?;
        }
        out.serialize_field("totalHours", &self.observed)?;
        out.serialize_field("warmupHours", &self.warmup)?;
        out.serialize_field("observedHours", &self.observed)?;
        out.serialize_field(
            "facilityTracks",
            &View(&self.dict, self.facilities.as_slice(), templates),
        )?;
        out.serialize_field(
            "operatorTracks",
            &View(&self.dict, self.operators.as_slice(), templates),
        )?;
        out.serialize_field("events", &self.events)?;
        out.end()
    }
}

struct View<'a, T: ?Sized>(&'a Dictionary, &'a T, Option<&'a Templates<'a>>);

impl<'a, T> Serialize for View<'a, [T]>
where
    View<'a, T>: Serialize,
{
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_seq(self.1.iter().map(|row| View(self.0, row, self.2)))
    }
}

impl Serialize for View<'_, FacilityTrack> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let f = self.1;
        let room = &self.0.rooms[f.room];
        let mut out = s.serialize_struct("FacilityTrack", 6)?;
        out.serialize_field("roomId", ROOM_IDS[f.room])?;
        out.serialize_field("roomName", &room.name)?;
        out.serialize_field("roomType", &room.kind)?;
        out.serialize_field("level", &f.level)?;
        out.serialize_field("averageEfficiency", &f.efficiency)?;
        out.serialize_field("slots", &View(self.0, f.slots.as_slice(), self.2))?;
        out.end()
    }
}

impl Serialize for View<'_, SlotTrack> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let t = self.1;
        let mut out = s.serialize_struct("SlotTrack", 4)?;
        out.serialize_field("slotKey", &self.0.slots[t.slot])?;
        out.serialize_field("slotIndex", &t.index)?;
        out.serialize_field("role", t.role)?;
        out.serialize_field(
            "intervals",
            &Intervals(self.0, &t.spans, Some(t.index), self.2),
        )?;
        out.end()
    }
}

impl Serialize for View<'_, OperatorTrack> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let t = self.1;
        let worker = &self.0.workers[t.worker];
        let mut out = s.serialize_struct("OperatorTrack", 9)?;
        out.serialize_field("operatorId", &worker.id)?;
        out.serialize_field("operatorName", worker.track_name())?;
        out.serialize_field("avatarUrl", &worker.avatar)?;
        out.serialize_field("workHours", &t.work)?;
        out.serialize_field("restHours", &t.rest)?;
        out.serialize_field("idleHours", &t.idle)?;
        out.serialize_field("exhaustedHours", &t.exhausted)?;
        out.serialize_field("workFraction", &t.fraction)?;
        out.serialize_field("intervals", &Intervals(self.0, &t.spans, None, self.2))?;
        out.end()
    }
}

struct Intervals<'a>(
    &'a Dictionary,
    &'a Track,
    Option<usize>,
    Option<&'a Templates<'a>>,
);

impl Serialize for Intervals<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let Self(dict, track, index, templates) = self;
        if let Some(t) = templates {
            return s.collect_seq(track.0.iter().map(|span| {
                let row = dict.row(span, *index);
                (
                    t.get_index_of(&key(span, *index))
                        .expect("every span is indexed before tracks are written"),
                    row.id,
                    row.start,
                    row.end,
                    row.duration,
                    row.start_morale,
                    row.end_morale,
                    row.efficiency_percent,
                    row.status,
                )
            }));
        }
        s.collect_seq(track.0.iter().map(|span| dict.row(span, *index)))
    }
}

struct IntervalId<'a> {
    prefix: &'static str,
    key: &'a str,
    time: &'a str,
}

impl Serialize for IntervalId<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_str(&format_args!("{}{}_{}", self.prefix, self.key, self.time))
    }
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Interval<'a> {
    id: IntervalId<'a>,
    start: f64,
    end: f64,
    duration: f64,
    operator_id: &'a str,
    operator_name: &'a str,
    avatar_url: &'a str,
    room_id: &'static str,
    room_name: &'a str,
    room_type: RoomType,
    slot_index: usize,
    slot_key: &'a str,
    is_dormitory: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    start_morale: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    end_morale: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    efficiency_percent: Option<f64>,
    status: Status,
}

struct RoomType(Option<Kind>);

impl Serialize for RoomType {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        match self.0 {
            Some(kind) => kind.serialize(s),
            None => s.serialize_str(""),
        }
    }
}

impl Dictionary {
    fn row<'a>(&'a self, span: &Span, slot_index: Option<usize>) -> Interval<'a> {
        let start = &self.starts[span.start];
        let worker = self.workers.get(span.worker);
        let operator_id = worker.map_or("", |w| w.id.as_str());
        let operator_name = worker.map_or("", |w| {
            if slot_index.is_some() {
                &w.name
            } else {
                w.track_name()
            }
        });
        let avatar_url = worker.map_or("", |w| w.avatar.as_str());
        let r = room(span.slot);
        let facility = self.rooms.get(r);
        let slot_key = self.slots.get(span.slot).map_or("", String::as_str);
        let (prefix, key) = if slot_index.is_some() {
            ("", slot_key)
        } else {
            ("op_", operator_id)
        };
        Interval {
            id: IntervalId {
                prefix,
                key,
                time: &start.text,
            },
            start: start.hours,
            end: span.end,
            duration: span.end - start.hours,
            operator_id,
            operator_name,
            avatar_url,
            room_id: ROOM_IDS.get(r).copied().unwrap_or(""),
            room_name: facility.map_or("闲置待机", |f| f.name.as_str()),
            room_type: RoomType(facility.map(|f| f.kind)),
            slot_index: slot_index.unwrap_or(0),
            slot_key,
            is_dormitory: span.bed,
            start_morale: span.first,
            end_morale: span.last,
            efficiency_percent: span.efficiency,
            status: span.status,
        }
    }
}
