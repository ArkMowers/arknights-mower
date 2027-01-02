//! Ordered room edits. A row can contain Current, Free or an operator.
//! A room is absent until it is addressed, so two identical boards may have
//! different pending work and different room confirmation order.

use crate::model::{CURRENT, FREE, NONE, Op, Room, Slot, WIDTH, room, slot};
use smallvec::SmallVec;
use std::{cmp::Ordering, sync::Arc};

pub type Row = SmallVec<[Op; WIDTH]>;

type Edit = (Room, Row);
type Edits = SmallVec<[Edit; 2]>;

/// A queued one-room release needs no heap storage. Multi-room previews
/// share the same ordered edits until one of their rows changes.
#[derive(Debug, Clone, Default)]
pub enum Rows {
    #[default]
    Empty,
    One(Edit),
    Many(Arc<Edits>),
}

impl std::ops::Deref for Rows {
    type Target = [Edit];

    fn deref(&self) -> &Self::Target {
        match self {
            Self::Empty => &[],
            Self::One(row) => std::slice::from_ref(row),
            Self::Many(rows) => rows,
        }
    }
}

impl std::ops::DerefMut for Rows {
    fn deref_mut(&mut self) -> &mut Self::Target {
        match self {
            Self::Empty => &mut [],
            Self::One(row) => std::slice::from_mut(row),
            Self::Many(rows) => Arc::make_mut(rows).as_mut_slice(),
        }
    }
}

impl PartialEq for Rows {
    fn eq(&self, other: &Self) -> bool {
        if let (Self::Many(left), Self::Many(right)) = (self, other)
            && Arc::ptr_eq(left, right)
        {
            return true;
        }
        **self == **other
    }
}
impl Eq for Rows {}
impl PartialOrd for Rows {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}
impl Ord for Rows {
    fn cmp(&self, other: &Self) -> Ordering {
        (**self).cmp(&**other)
    }
}

impl Rows {
    fn push(&mut self, row: Edit) {
        match self {
            Self::Empty => *self = Self::One(row),
            Self::One(_) => {
                let Self::One(first) = std::mem::take(self) else {
                    unreachable!()
                };
                *self = Self::Many(Arc::new(smallvec::smallvec![first, row]));
            }
            Self::Many(rows) => Arc::make_mut(rows).push(row),
        }
    }

    fn remove(&mut self, index: usize) -> Edit {
        if let Self::Many(rows) = self {
            return Arc::make_mut(rows).remove(index);
        }
        let Self::One(row) = std::mem::take(self) else {
            unreachable!()
        };
        row
    }

    pub fn retain(&mut self, mut keep: impl FnMut(&Edit) -> bool) {
        self.retain_mut(|row| keep(row));
    }

    pub fn retain_mut(&mut self, mut keep: impl FnMut(&mut Edit) -> bool) {
        match self {
            Self::Empty => {}
            Self::One(row) => {
                if !keep(row) {
                    *self = Self::Empty;
                }
            }
            Self::Many(rows) => Arc::make_mut(rows).retain_mut(keep),
        }
    }
}

impl IntoIterator for Rows {
    type Item = Edit;
    type IntoIter = smallvec::IntoIter<[Edit; 2]>;
    fn into_iter(self) -> Self::IntoIter {
        match self {
            Self::Empty => Edits::new(),
            Self::One(row) => smallvec::smallvec![row],
            Self::Many(rows) => Arc::unwrap_or_clone(rows),
        }
        .into_iter()
    }
}

impl<'a> IntoIterator for &'a mut Rows {
    type Item = &'a mut Edit;
    type IntoIter = std::slice::IterMut<'a, Edit>;
    fn into_iter(self) -> Self::IntoIter {
        self.iter_mut()
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Arrangement(pub Rows);

impl Arrangement {
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
    pub fn len(&self) -> usize {
        self.0.len()
    }
    pub fn has(&self, r: Room) -> bool {
        self.0.iter().any(|(room, _)| *room == r)
    }
    pub fn row(&self, r: Room) -> &[Op] {
        self.0
            .iter()
            .find(|(room, _)| *room == r)
            .map_or(&[], |(_, row)| row.as_slice())
    }
    pub fn get(&self, s: Slot) -> Op {
        self.row(room(s)).get(s % WIDTH).copied().unwrap_or(NONE)
    }
    pub fn set(&mut self, s: Slot, id: Op, len: usize) {
        let row = self.entry(room(s), len);
        if s % WIDTH >= row.len() {
            row.resize(s % WIDTH + 1, CURRENT)
        }
        row[s % WIDTH] = id;
    }
    pub fn entry(&mut self, r: Room, len: usize) -> &mut Row {
        let index = self
            .0
            .iter()
            .position(|(room, _)| *room == r)
            .unwrap_or_else(|| {
                self.0.push((r, smallvec::smallvec![CURRENT;len]));
                self.0.len() - 1
            });
        &mut self.0[index].1
    }
    pub fn insert(&mut self, r: Room, row: impl IntoIterator<Item = Op>) {
        *self.entry(r, 0) = row.into_iter().collect()
    }
    pub fn remove(&mut self, r: Room) -> Option<Row> {
        self.0
            .iter()
            .position(|(room, _)| *room == r)
            .map(|i| self.0.remove(i).1)
    }
    pub fn rows(&self) -> impl DoubleEndedIterator<Item = (Room, &[Op])> + '_ {
        self.0.iter().map(|(r, row)| (*r, row.as_slice()))
    }
    pub fn cells(&self) -> impl Iterator<Item = (Slot, Op)> + '_ {
        self.rows()
            .flat_map(|(r, row)| row.iter().enumerate().map(move |(i, &id)| (slot(r, i), id)))
    }
    pub fn names(&self) -> impl Iterator<Item = Op> + '_ {
        self.cells()
            .filter_map(|(_, id)| (id < CURRENT).then_some(id))
    }
    pub fn contains(&self, id: Op) -> bool {
        self.0.iter().any(|(_, row)| row.contains(&id))
    }
    pub fn strip(&mut self) {
        self.0
            .retain(|(_, row)| row.iter().any(|&id| id != CURRENT));
    }
    pub fn clear_name(&mut self, id: Op) {
        for (_, row) in &mut self.0 {
            for target in row {
                if *target == id {
                    *target = CURRENT
                }
            }
        }
        self.strip()
    }
    pub fn addressed(&self) -> u128 {
        self.cells().fold(
            0,
            |mask, (s, id)| if id == CURRENT { mask } else { mask | (1 << s) },
        )
    }
    pub fn overlay(&mut self, other: &Self, sizes: &[usize]) {
        for (s, id) in other.cells() {
            if id != CURRENT {
                self.set(s, id, sizes[room(s)])
            }
        }
    }
    pub fn equivalent(&self, other: &Self) -> bool {
        self.len() == other.len()
            && self
                .rows()
                .all(|(r, row)| other.has(r) && other.row(r) == row)
    }
    pub fn describe(&self, game: &crate::catalog::GameData) -> serde_json::Value {
        self.rows()
            .map(|(r, row)| {
                (
                    crate::model::ROOM_IDS[r].to_owned(),
                    serde_json::Value::from(
                        row.iter()
                            .map(|&id| match id {
                                CURRENT => "Current",
                                FREE => "Free",
                                NONE => "",
                                id => game.id(id),
                            })
                            .collect::<Vec<_>>(),
                    ),
                )
            })
            .collect()
    }
}

/// Bit membership for dense operator IDs. The catalog size is checked on import.
/// Iteration order for actual selections always comes from a roster or binding list.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct OpSet([u64; 16]);

impl OpSet {
    pub const LIMIT: usize = 1024;
    pub fn contains(&self, id: Op) -> bool {
        id < Self::LIMIT && (self.0[id >> 6] & (1u64 << (id & 63))) != 0
    }
    pub fn insert(&mut self, id: Op) -> bool {
        if id >= Self::LIMIT {
            return false;
        }
        let word = &mut self.0[id >> 6];
        let mask = 1u64 << (id & 63);
        let added = *word & mask == 0;
        *word |= mask;
        added
    }
    pub fn remove(&mut self, id: Op) {
        if id < Self::LIMIT {
            self.0[id >> 6] &= !(1u64 << (id & 63));
        }
    }
    pub fn is_empty(&self) -> bool {
        self.0.iter().all(|&word| word == 0)
    }
    pub fn intersects(&self, other: Self) -> bool {
        self.0.iter().zip(other.0).any(|(a, b)| a & b != 0)
    }
    pub fn union(mut self, other: Self) -> Self {
        for (a, b) in self.0.iter_mut().zip(other.0) {
            *a |= b;
        }
        self
    }
    pub fn ids(self) -> impl Iterator<Item = Op> {
        self.0
            .into_iter()
            .enumerate()
            .flat_map(|(block, mut word)| {
                std::iter::from_fn(move || {
                    if word == 0 {
                        return None;
                    }
                    let bit = word.trailing_zeros() as usize;
                    word &= word - 1;
                    Some(64 * block + bit)
                })
            })
    }
}
impl Extend<Op> for OpSet {
    fn extend<T: IntoIterator<Item = Op>>(&mut self, names: T) {
        for id in names {
            self.insert(id);
        }
    }
}
impl FromIterator<Op> for OpSet {
    fn from_iter<T: IntoIterator<Item = Op>>(names: T) -> Self {
        let mut set = Self::default();
        set.extend(names);
        set
    }
}
