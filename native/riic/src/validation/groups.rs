use super::{Issue, Preview};
use crate::{
    arrangement::OpSet,
    matching::{ordered_match, seeded_match},
    model::*,
    plan::{Binding, Plan},
};
use indexmap::IndexMap;

#[derive(Clone, Copy)]
struct Member<'a> {
    room: Room,
    columns: &'a [Binding],
}

impl Member<'_> {
    fn bound(&self, g: Group) -> bool {
        self.columns.iter().any(|b| b.group == g)
    }
}

// Match ordinary replacement choices first. If that leaves too few beds, seed
// a second search with a maximum matching restricted to required workers.
fn coverage(rows: &[(Op, Vec<Op>)], required: OpSet, beds: usize) -> Result<(), &'static str> {
    let fits = |assignments: &[(Op, Op)]| {
        let mut waiting = required;
        for &(_, cover) in assignments {
            waiting.remove(cover);
        }
        waiting.ids().take(beds + 1).count() <= beds
    };
    let Some(first) = ordered_match(rows, false) else {
        return Err("替班名单不能覆盖所有成员。");
    };
    if fits(&first) {
        return Ok(());
    }
    let preferred = rows
        .iter()
        .map(|(id, options)| {
            (
                *id,
                options
                    .iter()
                    .copied()
                    .filter(|&c| required.contains(c))
                    .collect::<Vec<_>>(),
            )
        })
        .collect::<Vec<_>>();
    let seed = ordered_match(&preferred, true).unwrap_or_default();
    if seeded_match(rows, &seed).is_some_and(|matching| fits(&matching)) {
        Ok(())
    } else {
        Err("有效宿舍床位不足。")
    }
}

pub(super) fn check(plan: &Plan, view: &Preview, errors: &mut Vec<Issue>) {
    // A duplicate uses its last slot for group rules, but keeps its first
    // insertion position, as in the editor's map of primary assignments.
    let mut owners = IndexMap::new();
    let mut free = 0;
    for (room, seat) in view.entries() {
        if seat.primary == FREE {
            if !dorm(room) {
                errors.push(Issue::invalid("Free 只能安排在宿舍。"));
            } else {
                free += 1;
            }
            if seat.bindings.len() > 1 || seat.bindings[0].group != 0 {
                errors.push(Issue::invalid("Free 不能配置绑组。"));
            }
        } else if seat.primary < CURRENT {
            owners.insert(
                seat.primary,
                Member {
                    room,
                    columns: &seat.bindings,
                },
            );
        }
    }
    let mut groups: IndexMap<Group, Vec<Op>> = IndexMap::new();
    for (&id, member) in &owners {
        for column in member.columns {
            if column.group != 0 {
                let group = groups.entry(column.group).or_default();
                if !group.contains(&id) {
                    group.push(id);
                }
            }
        }
    }
    let mut anchors = vec![false; plan.group_names.len()];
    for (&id, member) in &owners {
        let in_dorm = dorm(member.room);
        let fia = id == plan.fia;
        let multi = member.columns.len() > 1;
        let workaholic = view.workaholic.contains(id);
        let name = plan.game.name(id);
        if fia && (multi || member.columns[0].group != 0) {
            errors.push(Issue::invalid("菲亚梅塔不能参与绑组换班。"));
        }
        let mut normal = member.columns.iter().filter(|b| {
            b.group == 0
                || !groups[&b.group].iter().any(|&other| {
                    let owner = owners[&other];
                    id != other
                        && !dorm(owner.room)
                        && owner
                            .columns
                            .iter()
                            .any(|k| k.group == b.group && k.candidates.contains(&id))
                })
        });
        let first = normal.next();
        if multi {
            let mut names = Vec::new();
            for column in member.columns {
                let label = plan.name(column.group).trim();
                if names.contains(&label) {
                    errors.push(Issue::invalid("多绑组的组名不能重复，空组名最多一列。"));
                    break;
                }
                names.push(label);
            }
            if in_dorm
                && member
                    .columns
                    .iter()
                    .any(|b| plan.name(b.group).trim().is_empty())
            {
                errors.push(Issue::invalid(
                    "宿舍多绑组不能配置个人空组名列；个人轮休仅适用于非宿舍工作主班。",
                ));
            }
            if !in_dorm && !workaholic && first.is_none() {
                errors.push(Issue::invalid(format!(
                    "{name}的多绑组至少需要一个正常下班组（可使用空绑组）"
                )));
            }
        }
        if !in_dorm && view.required(plan, id) {
            if !multi {
                anchors[member.columns[0].group] = true;
            } else if let Some(b) = first
                && normal.next().is_none()
            {
                anchors[b.group] = true;
            }
        }
        for b in member.columns {
            let optional = !in_dorm
                && workaholic
                && (b.group == 0
                    || groups[&b.group]
                        .iter()
                        .all(|&op| view.workaholic.contains(op)));
            if multi && b.candidates.is_empty() && !optional {
                errors.push(Issue::invalid("多绑组的每一列均需配置替班。"));
            }
            let mut seen = OpSet::default();
            for &c in &b.candidates {
                if c == FREE {
                    if !in_dorm || b.group == 0 || fia {
                        errors.push(Issue::invalid("Free 替补仅用于非菲亚梅塔的宿舍绑组席位。"));
                    }
                    continue;
                }
                if !seen.insert(c) {
                    errors.push(Issue::new(
                        "DUPLICATE_REPLACEMENT",
                        format!("替补列表中存在重复干员：{}。", plan.game.name(c)),
                    ));
                }
                if in_dorm && fia && c != id {
                    continue;
                }
                if let Some(other) = owners.get(&c) {
                    let allowed = id != c
                        && (b.group != 0 && other.bound(b.group)
                            || plan.layout.kinds[member.room] == Kind::Trading
                                && plan.game.is_runner(c));
                    if !allowed {
                        errors.push(Issue::new(
                            "CONFLICTING_REPLACEMENT",
                            format!(
                                "替补干员 {} 必须为同一非空组内的其他主力或未在岗的替补。",
                                plan.game.name(c)
                            ),
                        ));
                    }
                }
            }
        }
    }

    for (g, ids) in groups {
        let name = plan.name(g);
        let workers = ids.iter().copied().filter(|id| !dorm(owners[id].room));
        let needs_anchor = workers.clone().next().is_none()
            || workers.clone().any(|id| !view.workaholic.contains(id));
        if needs_anchor && !anchors[g] {
            errors.push(Issue::invalid(format!("{name} 缺少决定上下班的工作主班：至少需要一名非宿舍、非零心情工作、非候补且只有一个正常下班组的主班。")));
        }
        let all_zero = ids
            .iter()
            .all(|&id| view.workaholic.contains(id) && !dorm(owners[&id].room));
        let required = workers.filter(|&id| view.required(plan, id)).collect();
        let mut beds = free;
        let mut choices = Vec::with_capacity(ids.len());
        for id in ids {
            let owner = owners[&id];
            let b = owner
                .columns
                .iter()
                .find(|b| b.group == g)
                .expect("group membership came from this binding");
            if dorm(owner.room) && b.candidates.contains(&FREE) {
                beds += 1;
                continue;
            }
            let candidates = b
                .candidates
                .iter()
                .copied()
                .filter(|&c| !plan.game.is_runner(c))
                .collect::<Vec<_>>();
            if !all_zero || !candidates.is_empty() {
                choices.push((id, candidates));
            }
        }
        if let Err(reason) = coverage(&choices, required, beds) {
            errors.push(Issue::invalid(format!("{name} 分组无法排班：{reason}")));
        }
    }
}
