//! Re-evaluate backup entries against the proposed arrangement. Every pass
//! starts from physical positions plus the surviving original intent. Only
//! explicitly triggered entries persist across a change of selection.
use super::*;

fn seed(d: &Data, intent: &Arrangement, shifts: &Transitions) -> Data {
    let mut trial = d.project(&[intent], &Transitions::new());
    trial.commit(shifts);
    trial
}

fn entry(d: &Data, old: u128, transition: &Arrangement, slots: &mut u128) -> Arrangement {
    let mut result = Arrangement::default();
    for (i, layer) in d.plan.layers.iter().enumerate() {
        if d.selection.plans & !old & (1 << i) == 0 {
            continue;
        }
        for (s, n) in layer.task.cells() {
            if n == CURRENT {
                continue;
            }
            let Some(&name) = transition.row(room(s)).get(s % WIDTH) else {
                continue;
            };
            if name != CURRENT {
                result.set(s, name, d.rules.sizes[room(s)]);
                *slots |= 1 << s;
            }
        }
    }
    result
}

fn record_veto(
    d: &Data,
    t: &mut Task,
    actual: &Data,
    intent: &Arrangement,
    returning: &[Group],
    entry: &Arrangement,
) {
    if returning.is_empty() && t.kind != T::On {
        return;
    }
    let old = actual.selection.plans;
    for (i, layer) in d.plan.layers.iter().enumerate() {
        if d.selection.plans & !old & (1 << i) == 0 {
            continue;
        }
        let observed = &d.plan.conditions.condition_observation_names[i];
        if observed.is_empty() {
            continue;
        }
        let mut explicit = layer.task.clone();
        for (r, row) in &mut explicit.0 {
            for (j, n) in row.iter_mut().enumerate() {
                if entry.get(slot(*r, j)) != *n {
                    *n = CURRENT;
                }
            }
        }
        // An ungrouped owner has no group transition. An observable
        // condition may explicitly keep its current cover on duty.
        let kept_cover = t.kind == T::On
            && explicit.cells().any(|(s, cover)| {
                let owner = intent.get(s);
                !dorm(room(s))
                    && actual.has(owner)
                    && actual.group(owner) == 0
                    && actual.spec(owner).home == s
                    && actual.at(s) == cover
                    && actual.replacements(owner).contains(&cover)
            });
        if kept_cover
            || shared::transitions(d, &explicit)
                .iter()
                .any(|(g, off)| *off && returning.contains(g))
        {
            let (conditions, names) = t.preview_veto.get_or_insert_with(Default::default);
            *conditions |= 1 << i;
            for &n in observed {
                if !names.contains(&n) {
                    names.push(n);
                }
            }
        }
    }
}

pub(super) fn complete(
    d: &Data,
    plan: &Arrangement,
    explicit: u128,
    slots: u128,
    pending: &[Task],
) -> Result<Arrangement, Preview> {
    correction::departure(d, plan, explicit, slots, pending, false, true, &[])?
        .ok_or_else(|| Preview::Resource("副表下班干员尚无可用恢复床位，保留原任务".into(), vec![]))
}

pub fn backup(d: &mut Data, t: &mut Task, pending: &[Task]) -> Result<(), Preview> {
    if t.preview_veto.is_some() {
        t.preview_veto = None;
    }
    if d.plan.layers.is_empty()
        || t.backup_active
        || t.started
        || !matches!(
            t.kind,
            T::On | T::Off | T::Exhaust | T::Correction | T::Reorder
        )
    {
        return Ok(());
    }
    let selected = d.select()?;
    let initial = d.swap(selected)?;
    let mut intent = retention::task_plan(&initial, t, intent::source(t), true);
    let original = d.selection.plans;
    let mut slots = t.explicit;
    let mut changes = shared::transitions(d, &intent);
    if changes
        .iter()
        .any(|(&g, &off)| off && requests::forced(d, g))
    {
        return Err(Preview::Blocked(
            "副表要求整组强制上班，等待副表退出".into(),
        ));
    }
    if t.locked {
        changes = t.shifts.clone();
    }
    let returning: Vec<_> = changes
        .iter()
        .filter_map(|(&g, &off)| (!off && d.group_resting(g)).then_some(g))
        .collect();
    let mut base = seed(d, &intent, &changes);
    let mut selection = base.select()?;
    let mut seen = vec![];
    for pass in 0..64 {
        if seen.iter().any(|(s, p)| *s == selection && p == &intent) {
            return Err(Preview::Blocked(
                "上下班副表推演出现循环，保留原任务，暂不执行换人".into(),
            ));
        }
        seen.push((selection, intent.clone()));
        let mut simulated = base.swap(selection)?;
        if intent::filter_exhausted(d, &simulated, t, &mut intent, &mut changes, slots) {
            base = seed(d, &intent, &changes);
            selection = base.select()?;
            continue;
        }
        let tasks = retention::pending(&simulated, pending);
        let transition = rules::transition(
            d,
            &mut simulated,
            original,
            selection.plans,
            &base,
            &tasks,
            &intent,
        )?;
        let activated = entry(&simulated, original, &transition, &mut slots);
        if !activated.is_empty() {
            record_veto(&simulated, t, d, &intent, &returning, &activated);
            rules::merge(&mut intent, &activated, &simulated);
            intent::cancel_returns(&simulated, &mut intent, slots);
            changes = if t.locked {
                t.shifts.clone()
            } else {
                intent::retained_shifts(d, &simulated, &intent)
            };
            changes.extend(shared::transitions(&simulated, &intent));
            base = seed(d, &intent, &changes);
        }
        let mut merged = intent.clone();
        rules::merge(&mut merged, &transition, &simulated);
        let alternative;
        let effective = if pass == 0 && selection == selected {
            &initial
        } else {
            alternative = d.swap(selection)?;
            &alternative
        };
        let (_, reserved) = beds::reservations(effective, &tasks, NONE);
        let final_plan = complete(effective, &merged, slots, reserved, &tasks)?;
        for (s, n) in final_plan.cells() {
            if !dorm(room(s)) || !effective.has(n) {
                continue;
            }
            let home = effective.spec(n).home;
            if home != NONE
                && slots & (1 << home) != 0
                && effective.replacements(n).contains(&merged.get(home))
                && merged.get(s) != n
            {
                intent.set(s, n, effective.rules.sizes[room(s)]);
                slots |= 1 << s;
            }
        }
        let mut shifts = shared::transitions(&simulated, &final_plan);
        if t.locked {
            shifts.extend(changes.iter().map(|(&g, &v)| (g, v)));
        } else {
            shifts.extend(intent::retained_shifts(d, &simulated, &intent));
        }
        shifts.extend(shared::transitions(&simulated, &intent));
        let projected = effective.project(&[&final_plan], &shifts);
        let next = projected.select()?;
        if next != selection {
            selection = next;
            continue;
        }
        t.backup_group = Some(selection.groups);
        t.shifts = shifts;
        t.explicit = slots;
        if selection == d.selection && final_plan == intent {
            t.plan = intent;
            t.intent = None;
            t.conditions = None;
        } else {
            let explicit = intent
                .names()
                .filter(|n| !t.admissions.contains(n))
                .collect();
            t.intent = Some(intent);
            t.conditions = Some(selection.plans);
            t.plan = final_plan;
            t.plan.strip();
            retention::record(d, &simulated, t, explicit);
        }
        return Ok(());
    }
    Err(Preview::Blocked(
        "上下班副表推演未收敛，保留原任务，暂不执行换人".into(),
    ))
}
