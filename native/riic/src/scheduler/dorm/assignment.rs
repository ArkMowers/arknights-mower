use super::{
    Arrangement, Bed, Data, Group, NONE, Op, OpSet, Slot, capacity, compare, effective,
    full_dynamic, full_filler, isolation_cost, order, resting_key, room, tier,
};
use crate::model::{DORM, OUTPUT};
use indexmap::IndexMap;

/// mowerAvailableFree
pub fn available_free(d: &Data, high: bool) -> isize {
    let (mut count, mut rooms, mut upper, mut lower) = (0, 0u32, 0, 0);
    for bed in d
        .beds
        .iter()
        .filter(|b| !b.group && d.effective_free(b, &[], &[]))
    {
        count += 1;
        rooms |= 1 << room(bed.position);
        if d.has(bed.name) {
            if tier(d, bed.name) <= 1 {
                upper += 1;
            } else {
                lower += 1;
            }
        }
    }
    let rooms = rooms.count_ones() as isize;
    if high {
        (rooms - upper).max(0)
    } else {
        count - lower - upper.max(rooms)
    }
}

/// mowerActiveHighRestingCount
pub fn active_high(d: &Data) -> usize {
    d.beds
        .iter()
        .filter(|b| {
            !b.group
                && d.has(b.name)
                && d.spec(b.name).high()
                && d.effective_free(b, &[], &[])
                && tier(d, b.name) != 6
        })
        .count()
}

/// mowerAverageMood
pub fn average_mood(d: &Data) -> f64 {
    let (mut current, mut total) = (0., 0.);
    for &id in d.order.iter() {
        let s = d.spec(id);
        if d.resting(id)
            || s.multi() && s.shift_group == 0
            || d.group(id) != 0 && s.dorm()
            || !s.high()
            || s.workaholic
            || d.group(id) != 0 && s.standby()
            || d.is_standby(id)
        {
            continue;
        }
        let mood = d.current_mood(id);
        if (0.0..=24.).contains(&mood) {
            current += mood - s.lower;
            total += s.upper - s.lower;
        }
    }
    if total != 0. { current / total } else { 0. }
}

/// mowerStandbyCandidates
pub fn standby_candidates(d: &Data, names: &[Op]) -> OpSet {
    let mut anchors = Vec::new();
    for &id in names {
        let s = d.spec(id);
        let obs = d.obs(id);
        if d.group(id) != 0
            && s.anchor()
            && obs.mood >= 0.
            && obs.mood < s.upper
            && d.current_mood(id) < s.upper
        {
            anchors.push(d.group(id));
        }
    }
    let mut has_anchor = false;
    for b in d
        .beds
        .iter()
        .filter(|b| !b.group && d.effective_free(b, &[], &[]))
    {
        let id = b.name;
        if d.has(id)
            && d.spec(id).anchor()
            && d.pos(id) == b.position
            && d.has_mood(id)
            && d.mood(id) < d.spec(id).upper
            && !d.complete(id)
        {
            has_anchor = true;
            if d.group(id) != 0 {
                anchors.push(d.group(id));
            }
        }
    }
    names
        .iter()
        .copied()
        .filter(|&id| {
            let s = d.spec(id);
            s.standby()
                && (anchors.contains(&d.group(id))
                    || s.independent()
                        && s.bindings
                            .iter()
                            .any(|b| b.group != 0 && anchors.contains(&b.group))
                    || d.group(id) == 0 && !s.independent() && has_anchor)
        })
        .collect()
}

pub(super) fn single_cost(position: Slot, beds: &[Bed]) -> u8 {
    let mut peers = beds.iter().filter(|b| room(b.position) == room(position));
    let first = peers.clone().map(|b| b.position).min();
    u8::from(first == Some(position) && peers.nth(1).is_some())
}

/// alphaFindDormSlot. Equal costs retain the first bed in configured order.
pub fn find_slot(
    d: &Data,
    id: Op,
    used: u128,
    active: &[Group],
    plan: &Arrangement,
    reserved: u128,
) -> Option<usize> {
    let level = tier(d, id);
    if d.complete(id) && !d.free_excluded(id) || level == 7 {
        return None;
    }
    let mut indices = order(d, active);
    if level > 1 && !d.rules.dorm_order.iter().any(|&(_, low)| low) {
        let vip = d.rules.sizes[DORM..OUTPUT]
            .iter()
            .filter(|&&n| n > 0)
            .count()
            .min(indices.len());
        indices.rotate_left(vip);
    }
    let mut test = capacity::Test::new(d, plan, active);
    indices.retain(|&i| {
        let b = &d.beds[i];
        used & (1 << i) == 0 && reserved & (1 << b.position) == 0 && test.takable(d, b, id, plan)
    });
    if indices.len() < 2 {
        return indices.first().copied();
    }
    let compatible: Vec<_> = if d.game().ops[id].single_recovery {
        d.beds
            .iter()
            .copied()
            .filter(|b| !b.group && effective(d, b, active))
            .collect()
    } else {
        vec![]
    };
    let cost = |i: usize| {
        let b = &d.beds[i];
        let single = single_cost(b.position, &compatible);
        let isolation = isolation_cost(d, id, b.position, plan);
        if b.name == NONE {
            return (0, 0i16, single, 0, isolation as f64);
        }
        let (level, _, mood) = resting_key(d, b.name);
        (
            if full_filler(d, b.name) { 1 } else { 2 },
            -i16::from(level),
            single,
            isolation,
            -mood,
        )
    };
    indices
        .into_iter()
        .map(|i| (i, cost(i)))
        .min_by(|a, b| compare(a.1, b.1))
        .map(|(i, _)| i)
}

/// mowerAssignDormGroup. Reserve a complete required group before applying
/// any bed edits. Optional members may remain away without cancelling the group.
pub fn assign_group(
    d: &mut Data,
    names: &[Op],
    active: &[Group],
    plan: &Arrangement,
    reserved: u128,
    reserved_by_name: &IndexMap<Op, u128>,
    preferred: &IndexMap<Op, u128>,
) -> Option<Vec<Bed>> {
    let optional = standby_candidates(d, names);
    let standby = |d: &Data, id| optional.contains(id) && !d.free_excluded(id);
    let mut required: Vec<_> = names
        .iter()
        .copied()
        .filter(|&id| !d.complete(id) || d.free_excluded(id))
        .collect();
    let rank = |id| (standby(d, id), full_dynamic(d, id), resting_key(d, id));
    required.sort_by(|&a, &b| compare(rank(a), rank(b)));
    let mut pending = plan.clone();
    let mut used = 0u128;
    let mut assignments = Vec::with_capacity(required.len());
    for id in required {
        let reserved = reserved_by_name.get(&id).copied().unwrap_or(reserved);
        let index = preferred
            .get(&id)
            .filter(|&&mask| mask != 0)
            .and_then(|&mask| find_slot(d, id, used, active, &pending, reserved | !mask))
            .or_else(|| find_slot(d, id, used, active, &pending, reserved));
        let Some(i) = index else {
            if standby(d, id) {
                continue;
            }
            return None;
        };
        let s = d.beds[i].position;
        pending.set(s, id, d.rules.sizes[room(s)]);
        assignments.push((i, id));
        used |= 1 << i;
    }
    Some(
        assignments
            .into_iter()
            .map(|(i, id)| {
                let b = &mut d.beds[i];
                b.name = id;
                b.time = None;
                *b
            })
            .collect(),
    )
}
