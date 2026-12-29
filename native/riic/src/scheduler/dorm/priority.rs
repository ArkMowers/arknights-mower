use super::{
    Arrangement, Bed, Data, FREE, NONE, Op, OpSet, Transitions,
    assignment::single_cost,
    compare,
    isolation::{completed, effective_beds, groups},
    resting_key, room, tier,
};
use indexmap::IndexMap;
use std::ops::Range;

const FILLER: usize = usize::MAX;

struct Quotas<'a> {
    beds: &'a [Bed],
    physical: &'a [Op],
    levels: &'a [usize],
    remaining: Vec<usize>,
    available: Vec<usize>,
    assigned: IndexMap<usize, Op>,
}
impl Quotas<'_> {
    fn allocate(&mut self, i: usize, name: Op, level: usize, quota: Range<usize>) {
        self.assigned.insert(i, name);
        if let Some(k) = quota.into_iter().find(|&k| self.remaining[k] == level) {
            self.remaining[k] = FILLER - 1;
        }
        if name != NONE
            && let Some(k) = self
                .available
                .iter()
                .position(|&k| self.beds[k].name == name)
        {
            self.available.remove(k);
        }
    }
    fn keep(&mut self, group: Range<usize>, completed_only: bool) {
        for i in group.clone() {
            let name = self.beds[i].name;
            let level = self.levels[i];
            if self.assigned.contains_key(&i) || name == NONE || completed_only && level != FILLER {
                continue;
            }
            if self.physical[i] == name
                && self.available.iter().any(|&j| self.beds[j].name == name)
                && self.remaining[group.clone()].contains(&level)
            {
                self.allocate(i, name, level, group.clone());
            }
        }
    }
    fn fill(&mut self, group: Range<usize>, include_fillers: bool) {
        for k in group.clone() {
            let level = self.remaining[k];
            if level == FILLER - 1 || !include_fillers && level == FILLER {
                continue;
            }
            let Some(i) = group.clone().find(|i| !self.assigned.contains_key(i)) else {
                break;
            };
            let name = self
                .available
                .iter()
                .find(|&&j| self.levels[j] == level)
                .map_or(NONE, |&j| self.beds[j].name);
            self.allocate(i, name, level, group.clone());
        }
    }
}

/// alphaPrioritizeRecovery. Protect whole rooms with in-flight edits, then
/// allocate rank quotas per single-target bed and per adjacent ordinary row.
pub fn prioritize(
    d: &Data,
    mut plan: Arrangement,
    preceding: &Arrangement,
    slots: u128,
    names: OpSet,
) -> Arrangement {
    if plan.is_empty() && preceding.is_empty() {
        return plan;
    }
    let p = d.project(&[preceding, &plan], &Transitions::new());
    let mut locked = 0u32;
    let mut reserved = slots;
    for &s in d.claims.reserved_beds.keys() {
        reserved |= 1 << s;
    }
    while reserved != 0 {
        locked |= 1 << room(reserved.trailing_zeros() as usize);
        reserved &= reserved - 1;
    }
    for b in d.beds.iter().filter(|b| !b.group) {
        if d.has(b.name)
            && !plan.contains(b.name)
            && !preceding.contains(b.name)
            && d.pos(b.name) != b.position
        {
            locked |= 1 << room(b.position);
        }
    }
    let mut beds = effective_beds(&p);
    for b in &beds {
        let id = b.name;
        if id != NONE
            && (!p.has(id)
                || names.contains(id)
                || p.complete(id) && !p.free_excluded(id)
                || tier(&p, id) == 7)
        {
            locked |= 1 << room(b.position);
        }
    }
    beds.retain(|b| locked & (1 << room(b.position)) == 0);
    let actual: Vec<_> = beds.iter().map(|b| d.at(b.position)).collect();
    if beds.iter().zip(&actual).all(|(b, &id)| b.name == id) {
        return plan;
    }
    let (first, ranges) = groups(&beds);
    let target = |range: &Range<usize>| first & (1 << beds[range.start].position) != 0;
    let keys: Vec<_> = beds.iter().map(|b| resting_key(&p, b.name)).collect();
    // Lower than every ordinary tier, each explicit rank has its own quota.
    let levels: Vec<_> = beds
        .iter()
        .enumerate()
        .map(|(i, b)| {
            if completed(&p, b.name) {
                return FILLER;
            }
            let (level, rank, _) = keys[i];
            if level == 0 {
                rank
            } else {
                OpSet::LIMIT + level as usize
            }
        })
        .collect();
    let mut remaining = levels.clone();
    remaining.sort_unstable();
    let mut available: Vec<_> = (0..beds.len()).filter(|&i| beds[i].name != NONE).collect();
    available.sort_by(|&i, &j| compare(keys[i], keys[j]));
    let mut quotas = Quotas {
        beds: &beds,
        physical: &actual,
        levels: &levels,
        remaining,
        available,
        assigned: IndexMap::new(),
    };
    for g in &ranges {
        quotas.keep(g.clone(), true);
    }
    for single in [true, false] {
        for g in ranges.iter().filter(|g| target(g) == single) {
            quotas.keep(g.clone(), false);
        }
        for g in ranges.iter().filter(|g| target(g) == single) {
            quotas.fill(g.clone(), false);
        }
    }
    for g in &ranges {
        quotas.fill(g.clone(), true);
    }
    let mut assignments = quotas.assigned;
    if ranges
        .iter()
        .any(|g| target(g) && assignments[&g.start] != actual[g.start])
    {
        let mut remaining: Vec<_> = (0..beds.len()).filter(|&i| levels[i] != FILLER).collect();
        assignments.retain(|_, v| completed(&p, *v));
        for g in &ranges {
            let free: Vec<_> = g.clone().filter(|i| !assignments.contains_key(i)).collect();
            let local: OpSet = free.iter().map(|&i| actual[i]).collect();
            remaining.sort_by(|&a, &b| {
                compare(keys[a], keys[b]).then_with(|| {
                    local
                        .contains(beds[b].name)
                        .cmp(&local.contains(beds[a].name))
                })
            });
            let mut selected: Vec<_> = remaining
                .drain(..free.len())
                .map(|i| beds[i].name)
                .collect();
            for &i in &free {
                if let Some(j) = selected.iter().position(|&id| id == actual[i]) {
                    assignments.insert(i, selected.remove(j));
                }
            }
            let mut values = selected.into_iter();
            for i in free {
                assignments
                    .entry(i)
                    .or_insert_with(|| values.next().unwrap());
            }
        }
    }
    // Keep single-target recovery providers out of the first multi-bed slot
    // if a compatible undisturbed destination exists.
    let mut providers: Vec<_> = assignments
        .values()
        .copied()
        .filter(|&id| p.has(id) && p.game().ops[id].single_recovery && !completed(&p, id))
        .collect();
    if !providers.is_empty() {
        providers.sort_by(|&a, &b| compare(resting_key(&p, a), resting_key(&p, b)));
        let all: Vec<_> = p
            .beds
            .iter()
            .copied()
            .filter(|b| !b.group && p.effective_free(b, &[], &[]))
            .collect();
        let mut placed = OpSet::default();
        for id in providers {
            let source = (0..beds.len()).find(|i| assignments[i] == id).unwrap();
            if single_cost(beds[source].position, &all) != 0
                && let Some(dest) = (0..beds.len()).find(|&i| {
                    let other = assignments[&i];
                    !placed.contains(other)
                        && single_cost(beds[i].position, &all) == 0
                        && (other == NONE || tier(&p, other) == tier(&p, id))
                })
            {
                let other = assignments[&dest];
                assignments.insert(source, other);
                assignments.insert(dest, id);
            }
            placed.insert(id);
        }
    }
    for (i, b) in beds.iter().enumerate() {
        let id = assignments[&i];
        if id != b.name {
            plan.set(
                b.position,
                if id == NONE { FREE } else { id },
                p.rules.sizes[room(b.position)],
            );
        }
    }
    plan
}
