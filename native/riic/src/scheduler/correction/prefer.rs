use super::{Arrangement, Data, OpSet, Scan, is_dorm_replacement, shared};
use crate::{
    model::*,
    scheduler::{recovery, urgent},
};
use smallvec::SmallVec;

fn protected(d: &Data, required: OpSet) -> OpSet {
    let mut names = urgent::active(d).union(required);
    let workers = |g: Group| {
        d.rules.members[g]
            .iter()
            .copied()
            .filter(|&id| !d.spec(id).dorm() && !d.spec(id).workaholic)
    };
    for &g in &d.rules.groups {
        let mut group = recovery::worker_ids(d, g);
        if group.clone().any(|n| d.resting(n))
            && group.any(|n| {
                d.spec(n).rest_full
                    && (d.obs(n).prediction
                        || !(recovery::mood_complete(d, n) || d.pos(n) == NONE && d.complete(n)))
            })
        {
            names.extend(workers(g));
        }
    }
    for id in names.ids() {
        let g = d.group(id);
        if g != 0 && d.spec(id).anchor() {
            names.extend(workers(g))
        }
    }
    names
}

fn unfinished(d: &Data, covered: &OpSet) -> OpSet {
    let mut names = OpSet::default();
    let mut groups = SmallVec::<[Group; 8]>::new();
    for &n in &d.rules.owners {
        let spec = d.spec(n);
        if !spec.high() || spec.workaholic || spec.dorm() || !d.resting(n) && !covered.contains(n) {
            continue;
        }
        let time = d
            .beds
            .iter()
            .rev()
            .find(|b| b.name == n)
            .and_then(|b| b.time);
        if time.map_or_else(
            || {
                d.candidate_mood(n)
                    .is_some_and(|m| m >= 0. && m < spec.upper)
            },
            |t| t > d.now,
        ) {
            names.insert(n);
            let g = d.group(n);
            if g != 0 && spec.anchor() && !groups.contains(&g) {
                groups.push(g);
            }
        }
    }
    for g in groups {
        let mut members = d.rules.members[g]
            .iter()
            .copied()
            .filter(|&n| !d.spec(n).dorm() && !d.spec(n).workaholic);
        if members.any(|n| {
            d.spec(n).anchor()
                && !d.resting(n)
                && !(d.pos(n) == NONE
                    && (d.spec(n).standby()
                        || d.complete(n)
                        || d.obs(n).stamp.is_some() && d.obs(n).mood >= d.spec(n).upper))
        }) {
            for &id in &d.rules.members[g] {
                if d.group(id) == g && !covered.contains(id) {
                    names.remove(id)
                }
            }
        } else {
            names.extend(
                d.rules.members[g]
                    .iter()
                    .copied()
                    .filter(|&n| !d.spec(n).dorm() && !d.spec(n).workaholic),
            )
        }
    }
    names
}

pub fn prefer(d: &Data, plan: &mut Arrangement) {
    if !plan.is_empty() {
        with_scan(d, &Scan::new(d), plan);
    }
}

pub(super) fn with_scan(d: &Data, scan: &Scan, plan: &mut Arrangement) {
    if plan.is_empty() {
        return;
    }
    let protected = protected(d, scan.required);
    let resting = unfinished(d, &scan.covered).union(protected);
    if resting.is_empty() {
        return;
    }
    let original = plan.clone();
    let mut reserved: OpSet = plan.names().filter(|&n| !resting.contains(n)).collect();
    for &n in d.order.iter() {
        if !d.working(n) {
            continue;
        }
        let target = original.get(d.pos(n));
        if matches!(target, NONE | CURRENT)
            || target == n
            || resting.contains(target) && d.replacements(target).contains(&n)
        {
            reserved.insert(n);
        }
    }
    let mut recall = SmallVec::<[Group; 8]>::new();
    for (r, row) in &mut plan.0 {
        if dorm(*r) {
            continue;
        }
        for (i, id) in row.iter_mut().enumerate() {
            let owner = *id;
            let home = slot(*r, i);
            if !resting.contains(owner) || d.spec(owner).home != home {
                continue;
            }
            let actual = scan.first[home];
            if actual == owner
                || d.has(actual)
                    && d.replacements(owner).contains(&actual)
                    && !d.claims.excluded.contains(actual)
            {
                *id = CURRENT;
                continue;
            }
            let candidate = d.candidate_list(owner).into_iter().find(|&n| {
                if !d.has(n)
                    || d.spec(n).high() && !shared::same_primary(d, owner, n, None)
                    || reserved.contains(n)
                    || resting.contains(n)
                    || d.claims.excluded.contains(n)
                    || is_dorm_replacement(d, n)
                    || d.claims.busy.contains(n)
                    || d.replacement_exhausted(n, owner)
                {
                    return false;
                }
                if !d.working(n) || room(d.pos(n)) == *r {
                    return true;
                }
                let replacement = original.get(d.pos(n));
                replacement < CURRENT && !resting.contains(replacement) && replacement != n
            });
            if let Some(n) = candidate {
                *id = n;
                reserved.insert(n);
            } else if protected.contains(owner) {
                *id = CURRENT
            } else if d.group(owner) != 0 && d.spec(owner).anchor() {
                let g = d.group(owner);
                if !recall.contains(&g) {
                    recall.push(g);
                }
            } else if d.spec(owner).exhaust && d.spec(owner).rest_full {
                *id = CURRENT
            }
        }
    }
    for group in recall {
        for &id in &d.rules.members[group] {
            let spec = d.spec(id);
            if d.group(id) == group && !spec.dorm() && spec.high() {
                plan.set(spec.home, id, d.rules.sizes[room(spec.home)])
            }
        }
    }
    for (r, row) in &mut plan.0 {
        for (i, n) in row.iter_mut().enumerate() {
            if *n < CURRENT && scan.first[slot(*r, i)] == *n && !d.needs_refresh(*n, 2.5, NONE) {
                *n = CURRENT
            }
        }
    }
    plan.strip()
}
