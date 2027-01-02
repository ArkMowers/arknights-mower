//! An ordinary return may break a retained shared-cover dependency only if
//! the whole return is legal and the successor cannot undo it.
//! Port of mowerRecoveryDependency.ts (MIT).
use super::{
    backup,
    data::{Data, Transitions},
    ordinary::Options,
    preview::{Preview, Proof},
    requests, shared, shift,
    task::{T, Task},
};
use crate::{arrangement::Arrangement, model::*};

/// A retention conflict elsewhere can outlive the binding that this return
/// releases. Reapply every explicit entry before accepting that exception.
fn proof_valid(
    projected: &Data,
    failed: &Task,
    returning: &[Group],
    blocked: &[Op],
    proof: Proof,
) -> bool {
    let Proof { rules, mut intent } = proof;
    let active = rules.selection.plans & !projected.selection.plans;
    let mut explicit = Arrangement::default();
    for (i, layer) in rules.plan.layers.iter().enumerate() {
        if active & (1 << i) != 0 {
            backup::merge(&mut explicit, &layer.task, &rules);
        }
    }
    backup::merge(&mut intent, &explicit, &rules);
    let mut changes = failed.shifts.clone();
    changes.extend(shared::transitions(&rules, &explicit));
    for &g in returning {
        if rules.group_resting(g)
            || changes.get(&g) == Some(&true)
            || requests::held(&rules, g, false)
            || blocked.iter().any(|n| rules.rules.members[g].contains(n))
        {
            return false;
        }
    }
    let slots = failed.explicit | projected.explicit(rules.selection);
    shared::normalize(&rules, &mut intent, &changes, slots)
}

pub fn verified(d: &Data, retained: &Task, candidate: &Task, pending: &[Task]) -> bool {
    if retained.failure.is_none()
        || retained.started
        || retained.backup_active
        || retained.locked
        || !retained.recovery_restore.is_empty()
        || candidate.kind != T::On
        || candidate.time > d.now
    {
        return false;
    }
    let returning: Vec<_> = shared::transitions(d, &candidate.plan)
        .into_iter()
        .filter_map(|(g, off)| (!off && d.group_resting(g)).then_some(g))
        .collect();
    if returning.is_empty() {
        return false;
    }
    let blocked: Vec<_> = retained
        .plan
        .cells()
        .filter_map(|(s, n)| {
            let g = d.group(d.rules.primary[s]);
            (!matches!(n, CURRENT | NONE) && g != 0 && returning.contains(&g) && !dorm(room(s)))
                .then_some(s)
        })
        .collect();
    let mut original = d.project(&[], &Transitions::new());
    let mut failed = retained.clone();
    let changes = shared::transitions(&original, &failed.plan);
    let blockers: Vec<_> = original
        .rules
        .followers
        .iter()
        .copied()
        .filter(|&id| {
            let spec = original.spec(id);
            if failed.explicit & (1 << spec.home) != 0
                || spec.home % WIDTH >= failed.plan.row(room(spec.home)).len()
                    && !spec.bindings.iter().any(|b| changes.contains_key(&b.group))
            {
                return false;
            }
            let groups = shared::resting_bindings(&original, id, &changes);
            groups.iter().any(|g| returning.contains(g))
                && shared::replacements(&original, id, &groups).is_empty()
        })
        .collect();
    if blocked.is_empty() && blockers.is_empty() {
        return false;
    }
    if shared::normalize(
        &original,
        &mut failed.plan.clone(),
        &changes,
        failed.explicit,
    ) {
        return false;
    }
    let mut q: Vec<_> = pending
        .iter()
        .filter(|t| t.id != retained.id && t.id != candidate.id)
        .cloned()
        .collect();
    let mut next = candidate.clone();
    q.push(next.clone());
    let shifts = shared::transitions(&original, &next.plan);
    let slots = next.explicit;
    if !shared::normalize(&original, &mut next.plan, &shifts, slots) {
        return false;
    }
    next.shifts = shared::transitions(&original, &next.plan);
    // Both proofs use the scheduler defaults. Only live income execution
    // disables run-order protection for ideal insertions.
    let options = Options {
        adjust_for_run_orders: true,
        ..Options::default()
    };
    if shift::prepare(&mut original, &mut next, &mut q, &options).is_err() {
        return false;
    }
    let selection = shift::selection(&original, &next);
    let Ok(rules) = original.swap(selection) else {
        return false;
    };
    let mut projected = rules.project(&[&next.plan], &Transitions::new());
    projected.commit(&next.shifts);
    let successor = shared::transitions(&projected, &failed.plan);
    let changed = selection.plans != original.selection.plans
        && !blocked.is_empty()
        && blocked
            .iter()
            .all(|&s| projected.rules.primary[s] != d.rules.primary[s]);
    let released = blockers.iter().any(|&id| {
        if !projected.has(id) || projected.rules.primary[original.spec(id).home] != id {
            return false;
        }
        let before = shared::resting_bindings(&original, id, &changes);
        let after = shared::resting_bindings(&projected, id, &successor);
        before
            .iter()
            .any(|g| returning.contains(g) && !after.contains(g) && !projected.group_resting(*g))
            && !shared::replacements(&projected, id, &after).is_empty()
    });
    let slots = failed.explicit;
    if !changed && !released || !shared::normalize(&projected, &mut failed.plan, &successor, slots)
    {
        return false;
    }
    failed.shifts = successor;
    q.retain(|t| t.id != next.id);
    q.push(failed.clone());
    match shift::prepare(&mut projected, &mut failed, &mut q, &options) {
        Err(Preview::Retention {
            names,
            proof: Some(proof),
            ..
        }) if released => proof_valid(&projected, &failed, &returning, &names, *proof),
        Err(_) => false,
        Ok(()) => {
            let Ok(effective) = projected.swap(shift::selection(&projected, &failed)) else {
                return false;
            };
            let slots = failed.explicit;
            let changes = failed.shifts.clone();
            shared::normalize(&effective, &mut failed.plan, &changes, slots)
        }
    }
}
