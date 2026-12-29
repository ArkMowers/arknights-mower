//! Group requests stay separate from room overlays. One-shot requests are
//! issued once per activation. An unfinished physical shift keeps its owner.
use super::{
    data::Data,
    shared,
    task::{T, Task},
};
use crate::{
    arrangement::OpSet,
    model::*,
    plan::{Mode, Request},
};

pub fn held(d: &Data, g: Group, forced: bool) -> bool {
    d.plan.requests(d.selection.plans).any(|r| {
        r.group == g && r.off && (r.mode == Mode::Forced || !forced && r.mode == Mode::While)
    })
}
pub fn forced(d: &Data, g: Group) -> bool {
    d.plan
        .requests(d.selection.plans)
        .any(|r| r.group == g && !r.off && r.mode == Mode::Forced)
}
pub fn forced_return(d: &Data, id: Op) -> bool {
    if !d.has(id) || d.spec(id).dorm() {
        return false;
    }
    let s = d.spec(id);
    s.bindings.iter().any(|b| forced(d, b.group))
        && (!s.multi()
            || s.bindings
                .iter()
                .all(|b| b.group == 0 || forced(d, b.group) || !d.group_resting(b.group)))
}
pub fn validate(d: &Data) -> Result<(), String> {
    let requests = d.plan.requests(d.selection.plans);
    for r in requests {
        if d.plan
            .requests(d.selection.plans)
            .any(|other| r.group == other.group && r.off != other.off)
        {
            return Err(format!(
                "生效副表对同一绑组安排了相反的上下班任务：{}",
                d.plan.name(r.group)
            ));
        }
        if !d.rules.members[r.group]
            .iter()
            .any(|&id| d.group(id) == r.group && d.spec(id).anchor())
        {
            return Err(format!("绑组任务找不到工作主班：{}", d.plan.name(r.group)));
        }
    }
    Ok(())
}
pub fn sync(
    d: &Data,
    q: &mut Vec<Task>,
    issued: &mut Vec<Request>,
    parked: &mut Vec<Task>,
    blocked: impl Fn(&Data, &[Op], &[Task]) -> bool,
) -> Result<(), String> {
    if issued.is_empty() && d.plan.layers.iter().all(|x| x.requests.is_empty()) {
        return Ok(());
    }
    validate(d)?;
    let active = |r: &Request| d.selection.plans & (1u128 << r.backup) != 0;
    let keep = |t: &Task| t.started || t.backup_active || t.request.as_ref().is_none_or(active);
    q.retain(|t| {
        keep(t)
            && !(t.kind == T::Exhaust
                && t.plan.is_empty()
                && !t.retains()
                && t.request.is_none()
                && !t.started
                && t.metadata
                    .split(',')
                    .filter_map(|id| d.game().resolve(id))
                    .any(|id| forced(d, d.group(id))))
    });
    parked.retain(keep);
    issued.retain(active);
    for request in d.plan.requests(d.selection.plans) {
        let g = request.group;
        let members = &d.rules.members[g];
        if q.iter().chain(parked.iter()).any(|t| {
            t.request
                .is_some_and(|r| r.group == g && r.off == request.off)
        }) || request.mode == Mode::Once && issued.contains(&request)
        {
            continue;
        }
        if d.group_resting(g) != request.off {
            if request.off && blocked(d, members, q) {
                continue;
            }
            let anchor = members
                .iter()
                .copied()
                .find(|&n| d.group(n) == g && d.spec(n).anchor())
                .expect("validated group");
            let mut t = Task::new(if request.off { T::Exhaust } else { T::On }, d.now)
                .meta(d.game().id(anchor));
            t.request = Some(request);
            if !request.off {
                for &n in members {
                    let s = d.spec(n).home;
                    if s != NONE {
                        t.plan.set(s, n, d.rules.sizes[room(s)])
                    }
                }
            }
            q.push(t);
        }
        if !issued.contains(&request) {
            issued.push(request)
        }
    }
    filter_held(d, q);
    Ok(())
}
pub fn filter_held(d: &Data, q: &mut Vec<Task>) {
    if !d
        .plan
        .requests(d.selection.plans)
        .any(|r| r.off && r.mode != Mode::Once)
    {
        return;
    }
    q.retain_mut(|t| {
        if t.kind != T::On
            || t.retains()
            || t.request.is_some()
            || t.exhaust_support
            || t.backup_active
            || t.started
            || t.locked
            || !t.recovery_restore.is_empty()
        {
            return true;
        }
        let mut blocked = OpSet::default();
        for (g, off) in shared::transitions(d, &t.plan) {
            if !off && held(d, g, false) {
                blocked.extend(d.rules.members[g].iter().copied())
            }
        }
        if blocked.is_empty() {
            return true;
        }
        for (r, row) in &mut t.plan.0 {
            for (i, id) in row.iter_mut().enumerate() {
                if blocked.contains(*id) || dorm(*r) && blocked.contains(d.at(slot(*r, i))) {
                    *id = CURRENT
                }
            }
        }
        t.plan.strip();
        if t.plan.is_empty() {
            return false;
        }
        t.intent = None;
        t.conditions = None;
        t.shifts.clear();
        true
    })
}
