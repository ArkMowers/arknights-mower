//! A room read can report two workers in the same slot until the departing
//! worker is cleared. Single-slot lookups use the first registered worker,
//! while a room read uses the last. Both views belong to the same preview.
use crate::{arrangement::OpSet, model::*};
use std::{ops::Deref, sync::Arc};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Positions(Arc<Index>);

#[derive(Clone, Debug, PartialEq, Eq)]
struct Index {
    len: usize,
    by_id: [Position; OpSet::LIMIT],
    first: [Op; SLOTS],
    last: [Op; SLOTS],
}

impl Deref for Positions {
    type Target = [Position];
    fn deref(&self) -> &[Position] {
        &self.0.by_id[..self.0.len]
    }
}

impl Positions {
    pub(super) fn new(len: usize) -> Self {
        assert!(len <= OpSet::LIMIT);
        Self(Arc::new(Index {
            len,
            by_id: [Position::default(); OpSet::LIMIT],
            first: [NONE; SLOTS],
            last: [NONE; SLOTS],
        }))
    }

    pub(crate) fn first(&self) -> &[Op; SLOTS] {
        &self.0.first
    }

    pub(crate) fn last(&self) -> &[Op; SLOTS] {
        &self.0.last
    }

    pub(super) fn reorder(&mut self, order: &[Op]) {
        let index = Arc::make_mut(&mut self.0);
        index.first.fill(NONE);
        index.last.fill(NONE);
        for &id in order {
            let s = index.by_id[id].slot();
            if s != NONE {
                if index.first[s] == NONE {
                    index.first[s] = id;
                }
                index.last[s] = id;
            }
        }
    }

    pub(super) fn assign(&mut self, id: Op, to: Slot, order: &[Op], registered: bool) {
        let index = Arc::make_mut(&mut self.0);
        let from = index.by_id[id].slot();
        index.by_id[id] = Position::new(to);
        if !registered || from == to {
            return;
        }
        if from != NONE {
            if index.first[from] == index.last[from] {
                index.first[from] = NONE;
                index.last[from] = NONE;
            } else {
                index.resolve(from, order);
            }
        }
        if to != NONE {
            if index.first[to] == NONE {
                index.first[to] = id;
                index.last[to] = id;
            } else {
                index.resolve(to, order);
            }
        }
    }
}

impl Index {
    fn resolve(&mut self, s: Slot, order: &[Op]) {
        let mut occupants = order.iter().copied().filter(|&n| self.by_id[n].slot() == s);
        self.first[s] = occupants.next().unwrap_or(NONE);
        self.last[s] = occupants.next_back().unwrap_or(self.first[s]);
    }
}
