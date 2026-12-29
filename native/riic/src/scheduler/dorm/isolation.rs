use super::{
    Arrangement, Bed, CURRENT, Data, FREE, NONE, Op, OpSet, Room, Slot, Transitions, WIDTH, dorm,
    order, room, slot, tier,
};
use crate::model::ROOMS;
use std::ops::Range;

/// mowerDormRoommates combines pending, reserved and physically occupied slots.
pub fn roommates(d: &Data, r: Room, except: Slot, plan: &Arrangement) -> Vec<Op> {
    let moving: OpSet = plan.names().collect();
    let mut result = Vec::new();
    for i in 0..d.rules.sizes[r] {
        let s = slot(r, i);
        if s == except {
            continue;
        }
        let mut id = plan.get(s);
        if id == CURRENT || i >= plan.row(r).len() {
            id = d
                .beds
                .iter()
                .rev()
                .find(|b| b.position == s)
                .map(|b| b.name)
                .filter(|&n| n != NONE)
                .unwrap_or_else(|| d.at(s));
            if moving.contains(id) {
                continue;
            }
        }
        if id < CURRENT {
            result.push(id);
        }
    }
    result
}

/// mowerDormIsolationCost
pub fn isolation_cost(d: &Data, id: Op, s: Slot, plan: &Arrangement) -> usize {
    if !d.plan.isolation.iter().any(|g| g.contains(id)) {
        return 0;
    }
    let mut occupied: OpSet = roommates(d, room(s), s, plan).into_iter().collect();
    occupied.remove(id);
    d.plan
        .isolation
        .iter()
        .filter(|g| g.contains(id))
        .map(|g| occupied.ids().filter(|&n| g.contains(n)).count())
        .sum()
}

pub(super) fn effective_beds(d: &Data) -> Vec<Bed> {
    order(d, &[])
        .into_iter()
        .map(|i| d.beds[i])
        .filter(|b| d.effective_free(b, &[], &[]))
        .collect()
}
pub(super) fn groups(beds: &[Bed]) -> (u128, Vec<Range<usize>>) {
    let mut first = [NONE; ROOMS];
    for b in beds {
        let r = room(b.position);
        first[r] = first[r].min(b.position);
    }
    let targets = first
        .iter()
        .filter(|&&s| s != NONE)
        .fold(0u128, |m, &s| m | (1 << s));
    let mut groups = Vec::<Range<usize>>::new();
    for (i, b) in beds.iter().enumerate() {
        let r = room(b.position);
        if let Some(g) = groups.last_mut()
            && first[r] != b.position
            && room(beds[g.start].position) == r
            && first[r] != beds[g.start].position
        {
            g.end += 1;
        } else {
            groups.push(i..i + 1);
        }
    }
    (targets, groups)
}

pub(super) fn completed(d: &Data, id: Op) -> bool {
    !d.has(id) || !d.free_excluded(id) && d.has_mood(id) && d.mood(id) >= d.spec(id).upper
}

/// planMowerDormIsolation. Recompute the cost of only the affected rooms.
/// Non-first beds of the same room share one recovery speed.
pub fn isolate(
    d: &Data,
    mut plan: Arrangement,
    mut slots: u128,
    mut names: OpSet,
    reallocating: OpSet,
) -> Arrangement {
    if d.plan.isolation.is_empty() || plan.is_empty() && reallocating.is_empty() {
        return plan;
    }
    let mut newcomers = reallocating;
    newcomers.extend(
        plan.cells()
            .filter_map(|(s, id)| (dorm(room(s)) && d.has(id) && !d.resting(id)).then_some(id)),
    );
    if newcomers.is_empty() {
        return plan;
    }
    let p = d.project(&[&plan], &Transitions::new());
    let beds = effective_beds(&p);
    let (targets, ranges) = groups(&beds);
    for &s in d.claims.reserved_beds.keys() {
        slots |= 1 << s;
    }
    for b in d.beds.iter().filter(|b| !b.group) {
        if d.has(b.name) && !plan.contains(b.name) && d.pos(b.name) != b.position {
            slots |= 1 << b.position;
            names.insert(b.name);
        }
    }
    let first = |i: usize| targets & (1 << beds[i].position) != 0;
    let movable: Vec<_> = beds
        .iter()
        .enumerate()
        .filter_map(|(i, b)| {
            (slots & (1 << b.position) == 0
                && !names.contains(b.name)
                && (b.name == NONE || p.has(b.name) && tier(&p, b.name) != 7)
                && (!first(i)
                    || newcomers.contains(b.name)
                    || !reallocating.is_empty() && b.name == NONE))
                .then_some(i)
        })
        .collect();
    if movable.len() < 2 {
        return plan;
    }
    let mut occupants: Vec<_> = beds.iter().map(|b| b.name).collect();
    let mut rank: Vec<_> = occupants
        .iter()
        .map(|&id| if completed(&p, id) { 8 } else { tier(&p, id) })
        .collect();
    let mut fixed = [[NONE; WIDTH]; ROOMS];
    for &id in p.order.iter() {
        let s = p.pos(id);
        if dorm(room(s)) {
            fixed[room(s)][s % WIDTH] = id;
        }
    }
    let cost = |r: Room, residents: &[Op]| {
        let mut row = fixed[r];
        for (b, &id) in beds.iter().zip(residents) {
            if room(b.position) == r {
                row[b.position % WIDTH] = id;
            }
        }
        let present: OpSet = row.into_iter().collect();
        d.plan
            .isolation
            .iter()
            .map(|g| {
                let count = present.ids().filter(|&id| g.contains(id)).count() as i32;
                count * (count - 1) / 2
            })
            .sum::<i32>()
    };
    let score = |rank: &[u8]| {
        let mut result = smallvec::SmallVec::<[u8; 20]>::from_slice(rank);
        for g in &ranges {
            result[g.clone()].sort_unstable();
        }
        result
    };
    for _ in 0..movable.len().pow(2) {
        let mut best = None;
        let mut key = (0, score(&rank), 0, 0);
        for (index, &a) in movable.iter().enumerate() {
            for &b in &movable[index + 1..] {
                let (ra, rb) = (room(beds[a].position), room(beds[b].position));
                let changes = usize::from(first(a)) + usize::from(first(b));
                if occupants[a] == occupants[b] || ra == rb && changes == 0 {
                    continue;
                }
                let delta = if ra == rb {
                    0
                } else {
                    let before = cost(ra, &occupants) + cost(rb, &occupants);
                    occupants.swap(a, b);
                    let after = cost(ra, &occupants) + cost(rb, &occupants);
                    occupants.swap(a, b);
                    after - before
                };
                if delta > 0 || delta == 0 && changes == 0 {
                    continue;
                }
                rank.swap(a, b);
                let candidate = (
                    delta,
                    score(&rank),
                    changes,
                    [occupants[a], occupants[b]]
                        .into_iter()
                        .filter(|&n| n != NONE && !newcomers.contains(n))
                        .count(),
                );
                rank.swap(a, b);
                if candidate < key {
                    key = candidate;
                    best = Some((a, b));
                }
            }
        }
        let Some((a, b)) = best else {
            break;
        };
        occupants.swap(a, b);
        rank.swap(a, b);
        for i in [a, b] {
            let s = beds[i].position;
            plan.set(
                s,
                if occupants[i] == NONE {
                    FREE
                } else {
                    occupants[i]
                },
                p.rules.sizes[room(s)],
            );
        }
    }
    plan
}
