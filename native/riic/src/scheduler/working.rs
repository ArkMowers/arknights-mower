//! Working substitution checks from mowerWorkingReplacement.ts (MIT).
//! A measurement changes admission evidence when its mood or rate changes.
//! Its timestamp alone cannot turn a blocked check into executable work.

use super::{
    coordination,
    data::Data,
    dorm, shared,
    task::{self, Failure, T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
};
use smallvec::SmallVec;
use std::sync::Arc;

pub type Target = (Slot, Op, Op);

pub use super::snapshot::Snapshot;
use super::snapshot::{Environment, Evidence};

fn candidates(d: &Data, owner: Op) -> Vec<Op> {
    let mut seen = OpSet::default();
    coordination::covers(d, owner, &[])
        .into_iter()
        .filter(|&n| seen.insert(n) && !d.game().is_runner(n))
        .collect()
}

pub fn applies(d: &Data, (s, owner, cover): Target) -> bool {
    !dorm(room(s))
        && room(s) != TRAIN
        && d.rules.primary[s] == owner
        && d.has(owner)
        && d.spec(owner).high()
        && d.has(cover)
        && !d.spec(cover).high()
        && !d.spec(cover).workaholic
        && d.pos(cover) == s
        && {
            // Only a distinct second option can start a working handoff.
            // Build the ordered list later if a check actually needs it.
            let bindings: SmallVec<[Group; 4]> = if d.spec(owner).multi() {
                shared::active_bindings(d, owner, &Default::default()).collect()
            } else {
                SmallVec::new()
            };
            let mut found = false;
            let mut alternative = false;
            shared::replacement_iter(d, owner, &bindings).any(|n| {
                if n < OpSet::LIMIT && !d.game().is_runner(n) {
                    found |= n == cover;
                    alternative |= n != cover;
                }
                found && alternative
            })
        }
}

fn reservations(d: &Data, q: &[Task], id: usize) -> (OpSet, u128) {
    let pending = q.iter().filter(|t| t.id != id);
    let (a, s) = dorm::reservations_iter(d, pending.clone(), NONE);
    let (b, t) = coordination::reserved_by(d, pending, None);
    (a.union(b), s | t)
}

fn measured(d: &Data, id: Op) -> bool {
    d.has(id) && !d.obs(id).prediction && d.obs(id).known() && d.obs(id).stamp <= Some(d.now)
}

/// Preserve the last actual measurement when a prediction replaces the sample.
pub fn snapshot(d: &Data, q: &[Task], t: &Task, products: &[Product; ROOMS]) -> Snapshot {
    let target = t.working_check.expect("working check");
    let (s, owner, cover) = target;
    let r = room(s);
    let list = candidates(d, owner);
    let (names, reserved) = reservations(d, q, t.id);
    let relevant: OpSet = [owner, cover]
        .into_iter()
        .chain(list.iter().copied())
        .collect();
    let mut slots = 1u128 << s;
    let operators = relevant
        .ids()
        .map(|id| {
            let pos = d.pos(id);
            if pos != NONE {
                slots |= 1 << pos;
            }
            let op = d.obs(id);
            let is_measured = measured(d, id);
            let sample = if is_measured {
                Some((op.mood, op.depletion.is_finite().then_some(op.depletion)))
            } else {
                t.working_source
                    .as_ref()
                    .and_then(|previous| previous.operators.iter().find(|e| e.id == id)?.sample)
            };
            let card = d.estimates.get(&id).and_then(|&(m, time)| {
                ((0.0..=24.).contains(&m)
                    && time <= d.now
                    && (!is_measured || Some(time) > op.stamp))
                    .then_some(m)
            });
            let w = d.spec(id);
            Evidence {
                id,
                pos,
                sample,
                lower: w.lower,
                upper: w.upper,
                full: w.rest_full,
                workaholic: w.workaholic,
                excluded: d.claims.excluded.contains(id),
                reserved: names.contains(id),
                card,
            }
        })
        .collect();
    let rules = (0..d.rules.sizes[r])
        .map(|i| {
            let id = d.rules.primary[slot(r, i)];
            let bindings = if d.has(id) {
                d.spec(id)
                    .bindings
                    .iter()
                    .map(|b| (b.group, b.candidates.clone()))
                    .collect()
            } else {
                Vec::new()
            };
            (id, bindings)
        })
        .collect();
    let mut occupants = Vec::new();
    let mut drained = Vec::new();
    for &id in d.order.iter() {
        if room(d.pos(id)) == r {
            occupants.push((id, d.pos(id)));
        }
        if d.spec(id).refresh_drained {
            drained.push((id, d.pos(id)));
        }
    }
    occupants.sort_unstable();
    drained.sort_unstable();
    let environment = Environment {
        rules,
        occupants,
        drained,
        product: products[r],
        planned: d.rules.products[r],
    };
    Snapshot {
        target,
        applies: applies(d, target),
        list,
        environment,
        operators,
        slots: slots & reserved,
    }
}

fn blocked_by_backup(d: &Data, s: Slot, replacement: Op) -> bool {
    if d.plan.layers.is_empty() {
        return false;
    }
    let mut edit = Arrangement::default();
    edit.set(s, replacement, d.rules.sizes[room(s)]);
    let projected = d.project(&[&edit], &Default::default());
    coordination::restores_cover(d, &projected, &edit) == Some(true)
}

/// Return whether a new executable check interrupts an idle run boundary.
pub fn sync(d: &Data, q: &mut Vec<Task>, products: &[Product; ROOMS]) -> bool {
    if d.rules.ranked_owners.is_empty() {
        q.retain(|t| t.working_check.is_none());
        return false;
    }
    let mut occupants = [NONE; SLOTS];
    for &id in d.order.iter() {
        let pos = d.pos(id);
        if pos != NONE && occupants[pos] == NONE {
            occupants[pos] = id;
        }
    }
    let mut targets = SmallVec::<[Target; 4]>::new();
    for &owner in &d.rules.ranked_owners {
        let spec = d.spec(owner);
        let target = (spec.home, owner, occupants[spec.home]);
        if applies(d, target) {
            targets.push(target);
        }
    }
    if targets.is_empty() {
        q.retain(|t| t.working_check.is_none());
        return false;
    }
    let mut concrete = 0u128;
    for t in q
        .iter()
        .filter(|t| t.working_check.is_none() && t.time <= d.now)
    {
        for (s, id) in t.plan.cells() {
            if id != CURRENT && (id == NONE || occupants[s] != id) {
                concrete |= 1 << s;
            }
        }
    }
    let mut existing = 0u128;
    let mut wake = false;
    let mut i = 0;
    while i < q.len() {
        let Some(target) = q[i].working_check else {
            i += 1;
            continue;
        };
        let bit = 1u128 << target.0;
        if !targets.contains(&target)
            || existing & bit != 0
            || concrete & bit != 0 && !q[i].retains()
        {
            q.remove(i);
            continue;
        }
        existing |= bit;
        let new = snapshot(d, q, &q[i], products);
        let t = &mut q[i];
        i += 1;
        // A condition can observe an operator outside this room. A changed
        // verdict on the same proposal is new evidence for its owner.
        if t.working_source.as_deref() == Some(&new)
            && t.failure
                .as_ref()
                .is_none_or(|f| f.names.iter().all(|&n| blocked_by_backup(d, target.0, n)))
        {
            continue;
        }
        if t.failure.take().is_some() {
            t.retained = true;
            t.dependency_wait = false;
            wake |= t.time <= d.now;
        }
        if !t.retains() {
            let cover = target.2;
            let op = d.obs(cover);
            let prior = t.working_source.as_deref();
            let rate = prior.and_then(|p| p.operators.iter().find(|e| e.id == cover)?.sample?.1);
            if prior.is_none_or(|p| p.environment != new.environment)
                || measured(d, cover)
                    && (op.mood <= d.spec(cover).lower
                        || op.depletion.is_finite()
                            && op.depletion > 0.
                            && rate != Some(op.depletion))
            {
                t.time = t.time.min(d.now);
                wake = true;
            }
        }
        t.working_source = Some(Arc::new(new));
    }
    for target in targets {
        if (existing | concrete) & (1 << target.0) != 0 {
            continue;
        }
        let mut t =
            Task::new(T::Empty, d.now).meta(format!("替班心情检查：{}", d.game().id(target.2)));
        t.working_check = Some(target);
        t.working_source = Some(Arc::new(snapshot(d, q, &t, products)));
        q.push(t);
        wake = true;
    }
    wake
}

/// The caller reads the slot only after checking applies(). A read may change
/// the occupant or cancel the request, so validate the target again here.
pub fn run(d: &Data, q: &mut Vec<Task>, id: usize, products: &[Product; ROOMS]) {
    let Some(i) = q.iter().position(|t| t.id == id) else {
        return;
    };
    let Some(target) = q[i].working_check else {
        return;
    };
    if !applies(d, target) {
        task::consume(q, id);
        return;
    }
    let (s, owner, cover) = target;
    let op = d.obs(cover);
    let retain = |q: &mut Vec<Task>, reason: &str, dependency: bool, names: Vec<Op>| {
        let evidence = snapshot(d, q, &q[i], products);
        let t = &mut q[i];
        t.working_source = Some(Arc::new(evidence));
        // These checks resume exclusively through sync(), using working_source.
        t.failure = Some(Arc::new(Failure {
            reason: reason.into(),
            names,
            rooms: vec![room(s)],
            ..Default::default()
        }));
        t.dependency_wait = dependency;
    };
    if !measured(d, cover) {
        retain(q, "替班心情检查未取得有效读数", false, vec![]);
        return;
    }
    if op.mood > d.spec(cover).lower {
        if !op.depletion.is_finite() || op.depletion <= 0. {
            retain(q, "替班心情仍高于下限，等待有效心情消耗观测", true, vec![]);
            return;
        }
        let due = d.now + us((op.mood - d.spec(cover).lower) / op.depletion);
        if q[i].retains() {
            let mut next = Task::new(T::Empty, due).meta(q[i].metadata.clone());
            next.working_check = Some(target);
            next.working_source = Some(Arc::new(snapshot(d, q, &next, products)));
            task::consume(q, id);
            q.push(next);
        } else {
            q[i].time = due;
            q[i].working_source = Some(Arc::new(snapshot(d, q, &q[i], products)));
        }
        return;
    }
    let (names, slots) = reservations(d, q, id);
    if names.contains(cover) || slots & (1 << s) != 0 {
        retain(q, "替班岗位仍由其他任务预约", false, vec![]);
        return;
    }
    let mut blocked = vec![];
    let replacement = candidates(d, owner)
        .into_iter()
        .filter(|&n| {
            n != cover
                && measured(d, n)
                && !names.contains(n)
                && !d.claims.excluded.contains(n)
                && (!d.spec(n).high() || shared::same_primary(d, owner, n, None))
                && !d.working(n)
                && !d.dorm_replacement(n, d.pos(n))
                && (!d.spec(n).rest_full
                    || !d.resting(n)
                    || d.candidate_mood(n).is_some_and(|m| m >= d.spec(n).upper))
                && (d.spec(n).workaholic
                    || d.candidate_mood(n).is_some_and(|m| m > d.spec(n).lower))
        })
        .find(|&n| {
            if blocked_by_backup(d, s, n) {
                blocked.push(n);
                return false;
            }
            true
        });
    let Some(next) = replacement else {
        let reason = if blocked.is_empty() {
            "替班达到个人心情下限，尚无可用候补"
        } else {
            "副表要求当前替班留岗，等待可执行的换人安排"
        };
        retain(q, reason, false, blocked);
        return;
    };
    let mut plan = Arrangement::default();
    plan.set(s, next, d.rules.sizes[room(s)]);
    q.push(Task::new(T::Correction, d.now).with_plan(plan));
    task::consume(q, id);
}
