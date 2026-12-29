//! Admission of derived arrangements. Keep each retained task's claims
//! separate so an exception for one owner cannot release another owner's slot.
use super::{
    data::Data,
    dorm as beds, retained,
    task::{ReleaseTargets, T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
};

struct Claim<'a> {
    task: &'a Task,
    names: OpSet,
    slots: u128,
    groups: Vec<Group>,
}
impl<'a> Claim<'a> {
    fn new(d: &Data, task: &'a Task) -> Self {
        let mut c = Self {
            task,
            names: OpSet::default(),
            slots: 0,
            groups: vec![],
        };
        for &n in task.targets(d.game()).keys() {
            c.remember(d, n)
        }
        for (s, n) in task.plan.cells() {
            if n == CURRENT || n == NONE && dorm(room(s)) {
                continue;
            }
            c.slots |= 1 << s;
            for id in [n, d.rules.primary[s], d.at(s)] {
                c.remember(d, id)
            }
        }
        for &g in &c.groups {
            c.names.extend(d.rules.members[g].iter().copied())
        }
        for id in c.names.ids() {
            let s = d.pos(id);
            if s != NONE {
                c.slots |= 1 << s
            }
        }
        c
    }
    fn remember(&mut self, d: &Data, id: Op) {
        if !self.names.insert(id) || !d.has(id) {
            return;
        }
        let mut remember = |g| {
            if g != 0 && !self.groups.contains(&g) {
                self.groups.push(g)
            }
        };
        if d.spec(id).multi() {
            for b in d.spec(id).bindings.iter() {
                remember(b.group)
            }
        } else {
            remember(d.group(id))
        }
    }

    fn conflicts(
        &self,
        d: &Data,
        t: &Task,
        mv: Move,
        returning: &[Group],
        recovering: OpSet,
    ) -> bool {
        let Move {
            slot: s,
            target,
            actor,
            current,
        } = mv;
        let owned = self.slots & (1 << s) != 0;
        if !owned
            && !self.names.contains(current)
            && !self.names.contains(actor)
            && !self.groups.contains(&d.group(actor))
        {
            return false;
        }
        if dorm(room(s))
            && actor == target
            && retained::pending_allows(d, self.task, actor, recovering)
        {
            let own = retained::pending_slots(d, self.task, actor, recovering) & (1 << s) != 0;
            if (own || !owned && !self.names.contains(current))
                && d.beds
                    .iter()
                    .find(|b| b.position == s)
                    .is_some_and(|b| beds::slot_takable(d, b, actor, &[d.group(actor)], &t.plan))
            {
                return false;
            }
        }
        if t.kind == T::On
            && d.has(actor)
            && actor == target
            && d.spec(actor).home == s
            && retained::bed_allows(d, self.task, actor)
        {
            return false;
        }
        !returning.iter().any(|&g| {
            d.rules.members[g].contains(&actor) && retained::may_return(d, self.task, g, Some(t))
        })
    }
}

#[derive(Clone, Copy)]
struct Move {
    slot: Slot,
    target: Op,
    actor: Op,
    current: Op,
}

fn strip(plan: &mut Arrangement) {
    plan.0
        .retain(|(_, row)| row.iter().any(|&n| !matches!(n, CURRENT | NONE)));
}
fn remove_dependent(d: &Data, plan: &mut Arrangement, mut removed: OpSet) {
    while !removed.is_empty() {
        let mut changed = false;
        for (r, row) in &mut plan.0 {
            for (i, id) in row.iter_mut().enumerate() {
                if !d.has(*id) {
                    continue;
                }
                let source = d.pos(*id);
                if source != NONE
                    && (!dorm(room(source)) || dorm(*r))
                    && source != slot(*r, i)
                    && removed.contains(d.rules.primary[source])
                {
                    removed.insert(*id);
                    *id = CURRENT;
                    changed = true;
                }
            }
        }
        if !changed {
            break;
        }
    }
    strip(plan)
}

fn remove_waiting(d: &Data, t: &mut Task, groups: &[Group]) -> bool {
    if t.kind != T::On {
        return true;
    }
    let mut removed = OpSet::default();
    if !d.claims.waiting.is_empty() {
        for (r, row) in &mut t.plan.0 {
            for (i, id) in row.iter_mut().enumerate() {
                let actor = if *id == FREE { d.at(slot(*r, i)) } else { *id };
                if d.claims.waiting.contains(actor) || groups.contains(&d.group(actor)) {
                    *id = CURRENT;
                    removed.insert(actor);
                }
            }
        }
    }
    remove_dependent(d, &mut t.plan, removed);
    !t.plan.is_empty()
}

fn actor_at(d: &Data, release: &ReleaseTargets, s: Slot, n: Op) -> Move {
    let current = d.at(s);
    let actor = if n == FREE {
        release.resident(s).unwrap_or(current)
    } else {
        n
    };
    Move {
        slot: s,
        target: n,
        actor,
        current,
    }
}

fn returning_groups(d: &Data, t: &Task) -> Vec<Group> {
    let mut groups = vec![];
    if matches!(t.kind, T::On | T::Correction) {
        for (s, n) in t.plan.cells() {
            let g = d.group(n);
            if g != 0
                && d.spec(n).anchor()
                && d.spec(n).home == s
                && (t.kind == T::Correction || d.resting(n))
                && !groups.contains(&g)
            {
                groups.push(g)
            }
        }
    }
    groups
}

fn trim(d: &Data, t: &mut Task, claims: &[Claim<'_>], recovering: OpSet, exempt: &[usize]) -> bool {
    if t.retains() {
        return true;
    }
    let releases = t.targets(d.game());
    let groups = returning_groups(d, t);
    let mut removed = OpSet::default();
    let mut blocked = OpSet::default();
    for i in 0..t.plan.0.len() {
        let r = t.plan.0[i].0;
        for j in 0..t.plan.0[i].1.len() {
            let n = t.plan.0[i].1[j];
            if matches!(n, CURRENT | NONE) {
                continue;
            }
            let mv = actor_at(d, &releases, slot(r, j), n);
            if claims
                .iter()
                .any(|c| !exempt.contains(&c.task.id) && c.conflicts(d, t, mv, &groups, recovering))
            {
                t.plan.0[i].1[j] = CURRENT;
                removed.insert(mv.actor);
                for &g in &groups {
                    if d.rules.members[g].contains(&mv.actor) {
                        blocked.extend(d.rules.members[g].iter().copied())
                    }
                }
            }
        }
    }
    if !blocked.is_empty() {
        for (r, row) in &mut t.plan.0 {
            for (i, id) in row.iter_mut().enumerate() {
                let actor = actor_at(d, &releases, slot(*r, i), *id).actor;
                if blocked.contains(actor) {
                    *id = CURRENT;
                    removed.insert(actor);
                }
            }
        }
    }
    remove_dependent(d, &mut t.plan, removed);
    if t.kind == T::Release {
        let mut targets = releases;
        targets.retain_free(&t.plan);
        t.set_targets(d.game(), targets);
    }
    !t.plan.is_empty()
}

pub fn admit(d: &Data, pending: &[Task], mut candidates: Vec<Task>, verify: bool) -> Vec<Task> {
    if candidates.is_empty() {
        return candidates;
    }
    let groups: Vec<_> = d
        .claims
        .waiting
        .ids()
        .map(|id| d.group(id))
        .filter(|&g| g != 0)
        .collect();
    candidates.retain_mut(|t| remove_waiting(d, t, &groups));
    let claims: Vec<_> = pending
        .iter()
        .filter(|t| t.retains())
        .map(|t| Claim::new(d, t))
        .collect();
    if claims.is_empty() || candidates.is_empty() {
        return candidates;
    }
    let recovering = retained::off_duty_full(d);
    candidates.retain_mut(|t| {
        if t.retains() {
            return true;
        }
        let exempt: Vec<usize> = claims
            .iter()
            .filter(|claim| verify && super::dependency::verified(d, claim.task, t, pending))
            .map(|claim| claim.task.id)
            .collect();
        let original = (!exempt.is_empty()).then(|| t.plan.clone());
        // Verification covers the complete candidate only.
        trim(d, t, &claims, recovering, &exempt)
            && original.as_ref().is_none_or(|old| old == &t.plan)
    });
    candidates
}
