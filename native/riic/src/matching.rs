//! Ordered replacement assignment and unordered bed-capacity tests.
use crate::model::Op;
use smallvec::SmallVec;

type Rows<C> = [(Op, C)];

/// The first vacant candidate takes precedence over displacing an earlier
/// assignment. Each search can visit a cover only once. The output follows
/// first occupation of a cover, even after that cover changes its owner.
pub fn ordered_match<C: AsRef<[Op]>>(rows: &Rows<C>, allow_partial: bool) -> Option<Vec<(Op, Op)>> {
    assign(rows, &[], allow_partial)
}

/// Preserve the maximum cover matching before adding self-return choices.
pub fn seeded_match<C: AsRef<[Op]>>(rows: &Rows<C>, seed: &[(Op, Op)]) -> Option<Vec<(Op, Op)>> {
    assign(rows, seed, false)
}

fn assign<C: AsRef<[Op]>>(
    rows: &Rows<C>,
    seed: &[(Op, Op)],
    allow_partial: bool,
) -> Option<Vec<(Op, Op)>> {
    // Row-local order is observable. Only membership and visits may be unordered.
    let mut assigned = Vec::with_capacity(rows.len());
    for &(name, cover) in seed {
        let row = rows
            .iter()
            .position(|(op, candidates)| *op == name && candidates.as_ref().contains(&cover))?;
        if assigned.iter().any(|&(i, c)| i == row || c == cover) {
            return None;
        }
        assigned.push((row, cover));
    }
    let mut seen = SmallVec::<[bool; 16]>::new();
    for i in 0..rows.len() {
        if !seed.is_empty() && assigned.iter().any(|&(j, _)| i == j) {
            continue;
        }
        seen.resize(assigned.len(), false);
        seen.fill(false);
        if !reserve(rows, i, &mut assigned, &mut seen) && !allow_partial {
            return None;
        }
    }
    for (i, _) in &mut assigned {
        *i = rows[*i].0;
    }
    Some(assigned)
}

fn reserve<C: AsRef<[Op]>>(
    rows: &Rows<C>,
    i: usize,
    assigned: &mut Vec<(usize, Op)>,
    seen: &mut [bool],
) -> bool {
    let candidates = rows[i].1.as_ref();
    for &cover in candidates {
        if !assigned.iter().any(|&(_, v)| v == cover) {
            assigned.push((i, cover));
            return true;
        }
    }
    for &cover in candidates {
        let j = assigned.iter().position(|&(_, v)| v == cover).unwrap();
        if !seen[j] {
            seen[j] = true;
            if reserve(rows, assigned[j].0, assigned, seen) {
                assigned[j].0 = i;
                return true;
            }
        }
    }
    false
}

/// Each row is a resident's allowed bed mask. Universal beds can be omitted
/// from all rows and counted separately. MAX admits every physical position.
/// Otherwise a set bit permits removing just that resident. The caller filters
/// out the requester and residents observed in more than one position.
/// None means that the result cannot be represented in one word.
pub fn capacity_mask(rows: &[u128], universal_count: usize) -> Option<u128> {
    let n = rows.len();
    if n > 128 {
        return None;
    }
    let shared = rows.iter().fold(u128::MAX, |a, &b| a & b);
    let required = n
        .saturating_sub(universal_count)
        .saturating_sub(shared.count_ones() as usize);
    if required == 0 {
        return Some(u128::MAX);
    }
    let union = rows.iter().fold(0u128, |a, &b| a | b) & !shared;
    if required == 1 {
        // Everyone except one fits on universal beds. Any additional edge
        // suffices, otherwise removing any single resident is necessary.
        return if union != 0 {
            Some(u128::MAX)
        } else {
            1u128.checked_shl(n as u32).map(|v| v - 1)
        };
    }
    if union.count_ones() as usize + 1 < required {
        return Some(0);
    }
    // Removing u columns adjacent to every row reduces maximum cardinality
    // from min(n, m + u) to m. Match only the restricted columns.
    let mut owners = [u8::MAX; 128];
    let mut missing = 0u128;
    let mut matched = 0;
    for i in 0..n {
        let mut seen = shared;
        if augment(rows, i, &mut owners, &mut seen) {
            matched += 1;
            if matched == required {
                return Some(u128::MAX);
            }
        } else {
            missing |= 1 << i;
            if n - missing.count_ones() as usize + 1 < required {
                return Some(0);
            }
        }
    }
    // One extra resident. Deleting a reachable row leaves the reduced maximum
    // unchanged, by reversing its alternating path from an unmatched row.
    let mut reached = missing;
    while missing != 0 {
        let i = missing.trailing_zeros() as usize;
        missing &= missing - 1;
        let mut edges = rows[i] & !shared;
        while edges != 0 {
            let owner = owners[edges.trailing_zeros() as usize];
            debug_assert_ne!(owner, u8::MAX);
            let bit = 1u128 << owner;
            missing |= bit & !reached;
            reached |= bit;
            edges &= edges - 1;
        }
    }
    (reached != u128::MAX).then_some(reached)
}

fn augment(rows: &[u128], i: usize, owners: &mut [u8; 128], seen: &mut u128) -> bool {
    loop {
        let edges = rows[i] & !*seen;
        if edges == 0 {
            return false;
        }
        let j = edges.trailing_zeros() as usize;
        *seen |= 1 << j;
        let owner = owners[j];
        if owner == u8::MAX || augment(rows, owner as usize, owners, seen) {
            owners[j] = i as u8;
            return true;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn preserves_preference_and_cover_insertion_order() {
        let mut rows = vec![(0, vec![2, 3]), (1, vec![2, 3])];
        assert_eq!(ordered_match(&rows, false), Some(vec![(0, 2), (1, 3)]));
        rows[1].1.pop();
        assert_eq!(ordered_match(&rows, false), Some(vec![(1, 2), (0, 3)]));
        rows[0].1.pop();
        let seed = ordered_match(&rows, true).unwrap();
        assert_eq!(seed, vec![(0, 2)]);
        assert_eq!(ordered_match(&rows, false), None);
        rows[0].1.push(0);
        rows[1].1.push(1);
        assert_eq!(seeded_match(&rows, &seed), Some(vec![(0, 2), (1, 1)]));
    }

    fn possible(rows: &[u128], free: u32, used: u128, skip: usize) -> bool {
        if rows.is_empty() {
            return true;
        }
        if skip == 0 {
            return possible(&rows[1..], free, used, usize::MAX);
        }
        let next = skip - 1;
        if free != 0 && possible(&rows[1..], free - 1, used, next) {
            return true;
        }
        let mut options = rows[0] & !used;
        while options != 0 {
            if possible(
                &rows[1..],
                free,
                used | (1 << options.trailing_zeros()),
                next,
            ) {
                return true;
            }
            options &= options - 1;
        }
        false
    }
    #[test]
    fn capacity_matches_exhaustive_single_deletions() {
        for n in 1..=5 {
            for bits in 0..1u128 << (3 * n) {
                let rows: Vec<_> = (0..n).map(|i| (bits >> (3 * i)) & 7).collect();
                for free in 0..=2 {
                    let expected = if possible(&rows, free, 0, usize::MAX) {
                        u128::MAX
                    } else {
                        (0..n)
                            .filter(|&i| possible(&rows, free, 0, i))
                            .fold(0, |mask, i| mask | (1 << i))
                    };
                    assert_eq!(
                        capacity_mask(&rows, free as usize),
                        Some(expected),
                        "{rows:?} + {free}"
                    );
                }
            }
        }
    }
    #[test]
    fn capacity_edges() {
        assert_eq!(capacity_mask(&[], 0), Some(u128::MAX));
        assert_eq!(capacity_mask(&[0, 0], 0), Some(0));
        assert_eq!(capacity_mask(&[0, 0, 1], 1), Some(3));
        assert_eq!(capacity_mask(&[0; 129], 129), None);
        assert_eq!(capacity_mask(&[0; 128], 127), None);
        assert_eq!(capacity_mask(&[1 << 127, 2], 0), Some(u128::MAX));
    }
}
