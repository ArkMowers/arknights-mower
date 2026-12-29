use super::Placement;
use crate::{catalog::GameData, model::*};
use indexmap::IndexSet;
use serde::{Serialize, Serializer};
use std::sync::{Arc, LazyLock};

static NAMES: LazyLock<[String; SLOTS]> = LazyLock::new(|| std::array::from_fn(slot_name));

/// One slot array per distinct physical layout, shared by the timeline and
/// the report encoder. No per-cell string or JSON object is built on this path.
pub struct Positions {
    pub(super) game: Arc<GameData>,
    pub(super) rows: IndexSet<Placement>,
}
impl Positions {
    pub(crate) fn len(&self) -> usize {
        self.rows.len()
    }
    pub(crate) fn placement(&self, i: usize) -> impl Iterator<Item = (Slot, bool, &str, Op)> {
        let row = &self.rows[i];
        [false, true].into_iter().flat_map(move |bed| {
            row.cells(bed)
                .map(move |(s, id)| (s, bed, self.game.id(id), id))
        })
    }
    pub(crate) fn packed(&self) -> impl Serialize + '_ {
        Packed(self)
    }
}

impl Placement {
    fn cells(&self, beds: bool) -> impl Iterator<Item = (Slot, Op)> + '_ {
        self.slots
            .iter()
            .enumerate()
            .filter(move |&(s, &id)| id != u16::MAX && (self.beds & (1 << s) != 0) == beds)
            .map(|(s, &id)| (s, usize::from(id)))
    }
}

struct Named<'a>(&'a Placement, bool, &'a GameData);
impl Serialize for Named<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_map(
            self.0
                .cells(self.1)
                .map(|(pos, id)| (&NAMES[pos], self.2.id(id))),
        )
    }
}
pub(super) struct Layouts<'a>(pub &'a IndexSet<Placement>, pub &'a GameData);
impl Serialize for Layouts<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_seq(
            self.0
                .iter()
                .map(|row| (Named(row, false, self.1), Named(row, true, self.1))),
        )
    }
}
impl Serialize for Positions {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        Layouts(&self.rows, &self.game).serialize(s)
    }
}
struct Packed<'a>(&'a Positions);
// A single cell encodes a catalog index and a physical slot. Work and
// bed placement remain separate, in ascending slot order within each list.
struct Pairs<'a>(&'a Placement, bool);
impl Serialize for Pairs<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_seq(self.0.cells(self.1).map(|(pos, id)| id * SLOTS + pos))
    }
}
struct Rows<'a>(&'a Positions);
impl Serialize for Rows<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        s.collect_seq(
            self.0
                .rows
                .iter()
                .map(|row| (Pairs(row, false), Pairs(row, true))),
        )
    }
}
impl Serialize for Packed<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        use serde::ser::SerializeStruct;
        let ids: Vec<_> = (0..self.0.game.len()).map(|i| self.0.game.id(i)).collect();
        let mut out = s.serialize_struct("Positions", 3)?;
        out.serialize_field("slots", NAMES.as_slice())?;
        out.serialize_field("operators", &ids)?;
        out.serialize_field("rows", &Rows(self.0))?;
        out.end()
    }
}
