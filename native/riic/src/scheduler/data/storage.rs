//! A preview usually reads most of its parent's columns without changing them.
//! Keep a contiguous slice for the skills engine and copy only on the first write.
use super::Group;
use indexmap::IndexMap;
use smallvec::SmallVec;
use std::{
    ops::{Deref, DerefMut},
    sync::Arc,
};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Column<T>(Arc<[T]>);

impl<T> From<Vec<T>> for Column<T> {
    fn from(values: Vec<T>) -> Self {
        Self(values.into())
    }
}

impl<T> Deref for Column<T> {
    type Target = [T];

    fn deref(&self) -> &[T] {
        &self.0
    }
}

impl<T: Clone> DerefMut for Column<T> {
    fn deref_mut(&mut self) -> &mut [T] {
        Arc::make_mut(&mut self.0)
    }
}

impl<'a, T> IntoIterator for &'a Column<T> {
    type Item = &'a T;
    type IntoIter = std::slice::Iter<'a, T>;

    fn into_iter(self) -> Self::IntoIter {
        self.iter()
    }
}

impl<'a, T: Clone> IntoIterator for &'a mut Column<T> {
    type Item = &'a mut T;
    type IntoIter = std::slice::IterMut<'a, T>;

    fn into_iter(self) -> Self::IntoIter {
        self.iter_mut()
    }
}

/// Recovery and card evidence can survive many unrelated previews. A
/// transition often invalidates a group that has no recorded evidence.
#[derive(Clone, Debug, Default)]
pub struct EvidenceMap<V>(Arc<IndexMap<usize, V>>);

impl<V> Deref for EvidenceMap<V> {
    type Target = IndexMap<usize, V>;

    fn deref(&self) -> &Self::Target {
        &self.0
    }
}

impl<V: Clone> DerefMut for EvidenceMap<V> {
    fn deref_mut(&mut self) -> &mut Self::Target {
        Arc::make_mut(&mut self.0)
    }
}

impl<V: Clone> EvidenceMap<V> {
    pub fn shift_remove(&mut self, key: &usize) -> Option<V> {
        if self.is_empty() || !self.contains_key(key) {
            return None;
        }
        self.deref_mut().shift_remove(key)
    }
}

/// Most room edits only change one or two groups. Replacing the state of
/// a group keeps its first position, as in the scheduler's ordered map.
#[derive(Clone, Debug, Default)]
pub struct Transitions(SmallVec<[(Group, bool); 2]>);

impl Transitions {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn clear(&mut self) {
        self.0.clear()
    }
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
    pub fn get(&self, group: &Group) -> Option<&bool> {
        self.0
            .iter()
            .find(|(g, _)| g == group)
            .map(|(_, value)| value)
    }
    pub fn contains_key(&self, group: &Group) -> bool {
        self.get(group).is_some()
    }
    pub fn insert(&mut self, group: Group, off: bool) -> Option<bool> {
        if let Some((_, value)) = self.0.iter_mut().find(|(g, _)| *g == group) {
            return Some(std::mem::replace(value, off));
        }
        self.0.push((group, off));
        None
    }
    pub fn insert_if_absent(&mut self, group: Group, off: bool) {
        if !self.contains_key(&group) {
            self.0.push((group, off));
        }
    }
    pub fn shift_remove(&mut self, group: &Group) -> Option<bool> {
        let i = self.0.iter().position(|(g, _)| g == group)?;
        Some(self.0.remove(i).1)
    }
    pub fn values(&self) -> impl Iterator<Item = &bool> {
        self.0.iter().map(|(_, off)| off)
    }
    pub fn iter(&self) -> TransitionIter<'_> {
        self.0.iter().map(|(group, off)| (group, off))
    }
}

impl PartialEq for Transitions {
    fn eq(&self, other: &Self) -> bool {
        self.0.len() == other.0.len() && self.iter().all(|(g, off)| other.get(g) == Some(off))
    }
}
impl Eq for Transitions {}

type TransitionIter<'a> = std::iter::Map<
    std::slice::Iter<'a, (Group, bool)>,
    fn(&'a (Group, bool)) -> (&'a Group, &'a bool),
>;
impl<'a> IntoIterator for &'a Transitions {
    type Item = (&'a Group, &'a bool);
    type IntoIter = TransitionIter<'a>;
    fn into_iter(self) -> Self::IntoIter {
        self.iter()
    }
}
impl IntoIterator for Transitions {
    type Item = (Group, bool);
    type IntoIter = smallvec::IntoIter<[(Group, bool); 2]>;
    fn into_iter(self) -> Self::IntoIter {
        self.0.into_iter()
    }
}
impl Extend<(Group, bool)> for Transitions {
    fn extend<I: IntoIterator<Item = (Group, bool)>>(&mut self, iter: I) {
        for (group, off) in iter {
            self.insert(group, off);
        }
    }
}
impl FromIterator<(Group, bool)> for Transitions {
    fn from_iter<I: IntoIterator<Item = (Group, bool)>>(iter: I) -> Self {
        let mut changes = Self::new();
        changes.extend(iter);
        changes
    }
}
impl<const N: usize> From<[(Group, bool); N]> for Transitions {
    fn from(value: [(Group, bool); N]) -> Self {
        value.into_iter().collect()
    }
}

/// Previews change the state of existing groups far more often than they
/// introduce a new group. Share the registration order, but keep the
/// masks in the preview itself. Large group IDs use the ordered value.
#[derive(Clone, Debug, PartialEq, Eq, Default)]
pub struct ShiftState {
    ordered: Arc<Transitions>,
    known: u128,
    resting: u128,
    // Callers can stage shifts before Data::commit. Remember those writes
    // until the bindings in this particular preview have caught up.
    changed: u128,
}

impl ShiftState {
    #[cfg(test)]
    pub(super) fn shares_order(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.ordered, &other.ordered)
    }
    pub(super) fn covers(&self, groups: Option<u128>) -> bool {
        groups.is_some_and(|mask| self.known & mask == mask)
    }
    #[inline]
    pub fn get(&self, &g: &Group) -> Option<&bool> {
        if g >= u128::BITS as usize {
            return self.ordered.get(&g);
        }
        let bit = 1 << g;
        if self.known & bit == 0 {
            None
        } else if self.resting & bit != 0 {
            Some(&true)
        } else {
            Some(&false)
        }
    }

    pub fn insert(&mut self, g: Group, off: bool) -> Option<bool> {
        let old = self.get(&g).copied();
        if old == Some(off) {
            return old;
        }
        if g < u128::BITS as usize {
            let bit = 1 << g;
            self.changed |= bit;
            if old.is_none() {
                Arc::make_mut(&mut self.ordered).0.push((g, false));
            }
            self.known |= bit;
            if off {
                self.resting |= bit;
            } else {
                self.resting &= !bit;
            }
        } else {
            Arc::make_mut(&mut self.ordered).insert(g, off);
            // A group outside the mask requires checking every follower.
            self.changed = u128::MAX;
        }
        old
    }

    pub(super) fn take_changed(&mut self) -> u128 {
        std::mem::take(&mut self.changed)
    }

    pub fn is_empty(&self) -> bool {
        self.ordered.is_empty()
    }

    pub fn iter(&self) -> impl Iterator<Item = (&Group, &bool)> {
        self.ordered.iter().map(|(g, large)| {
            let off = if *g >= u128::BITS as usize {
                large
            } else if self.resting & (1 << g) != 0 {
                &true
            } else {
                &false
            };
            (g, off)
        })
    }
    pub fn transitions(&self) -> Transitions {
        self.iter().map(|(&g, &off)| (g, off)).collect()
    }
}
