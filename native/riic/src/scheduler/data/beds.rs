use super::{Bed, Column};
use std::{
    ops::{Deref, Index, IndexMut, RangeTo},
    slice::SliceIndex,
};

/// A reservation may disagree with the observed roster until the next
/// projection. Track that disagreement separately in every preview, even
/// when it still shares all of the actual readings with its parent.
#[derive(Clone, Debug)]
pub struct Beds {
    entries: Column<Bed>,
    dirty: u64,
}

fn prefix_mask(len: usize) -> u64 {
    // The full column can use every bit of the mask.
    debug_assert!(len <= u64::BITS as usize);
    ((1u128 << len) - 1) as u64
}

impl Beds {
    pub(super) fn dirty(&self) -> u64 {
        self.dirty
    }
    pub(super) fn invalidate(&mut self, indexes: u64) {
        self.dirty |= indexes;
    }
    pub(super) fn settled(&mut self) {
        self.dirty = 0;
    }
    pub(in crate::scheduler) fn confirm(&mut self, index: usize) {
        self.dirty &= !(1 << index);
    }
    pub fn iter_mut(&mut self) -> std::slice::IterMut<'_, Bed> {
        self.dirty = prefix_mask(self.len());
        self.entries.iter_mut()
    }
}

impl From<Vec<Bed>> for Beds {
    fn from(entries: Vec<Bed>) -> Self {
        Self {
            dirty: prefix_mask(entries.len()),
            entries: entries.into(),
        }
    }
}

impl PartialEq for Beds {
    fn eq(&self, other: &Self) -> bool {
        self.entries == other.entries
    }
}

impl Deref for Beds {
    type Target = [Bed];
    fn deref(&self) -> &[Bed] {
        &self.entries
    }
}

impl<I: SliceIndex<[Bed]>> Index<I> for Beds {
    type Output = I::Output;
    fn index(&self, i: I) -> &Self::Output {
        &self.entries[i]
    }
}

impl IndexMut<usize> for Beds {
    fn index_mut(&mut self, i: usize) -> &mut Bed {
        self.dirty |= 1 << i;
        &mut self.entries[i]
    }
}

impl IndexMut<RangeTo<usize>> for Beds {
    fn index_mut(&mut self, range: RangeTo<usize>) -> &mut [Bed] {
        self.dirty |= prefix_mask(range.end);
        &mut self.entries[range]
    }
}

impl<'a> IntoIterator for &'a Beds {
    type Item = &'a Bed;
    type IntoIter = std::slice::Iter<'a, Bed>;
    fn into_iter(self) -> Self::IntoIter {
        self.iter()
    }
}

impl<'a> IntoIterator for &'a mut Beds {
    type Item = &'a mut Bed;
    type IntoIter = std::slice::IterMut<'a, Bed>;
    fn into_iter(self) -> Self::IntoIter {
        self.iter_mut()
    }
}
