//! Backup shifts can displace a primary or a protected bed occupant.
//! Evaluate every admission on one projected arrangement before publishing it.
use super::{Arrangement, Data, OpSet, Task, Transitions, beds, shared};
use crate::model::*;
use indexmap::{IndexMap, IndexSet};

pub struct Blocked {
    pub names: Vec<Op>,
    pub projection: Data,
    pub explicit: u128,
    pub reserved: u128,
}

impl std::fmt::Debug for Blocked {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Blocked")
            .field("names", &self.names)
            .field("explicit", &self.explicit)
            .field("reserved", &self.reserved)
            .finish_non_exhaustive()
    }
}

pub(super) fn replacement(d: &Data, n: Op, cover: Op) -> bool {
    let spec = d.spec(n);
    if spec.multi() {
        let changes = Transitions::new();
        let mut groups = shared::active_bindings(d, n, &changes).peekable();
        if groups.peek().is_some() {
            return groups.all(|g| spec.candidates(g).contains(&cover));
        }
    }
    d.replacements(n).contains(&cover)
}

/// A concrete backup cover with a resting group can outlive an interrupted
/// admission. A vacant workplace alone cannot establish that obligation.
pub fn covered(d: &Data, n: Op) -> bool {
    covered_with(d, n, |s| d.at(s))
}

/// Only a workplace addressed by a backup task can have a protected cover.
/// Inspect those slots once for all passes over this correction's fixed board.
pub(super) fn coverage(d: &Data, first: &[Op; SLOTS]) -> OpSet {
    let mut slots = d.rules.backup_slots;
    let mut names = OpSet::default();
    while slots != 0 {
        let s = slots.trailing_zeros() as usize;
        slots &= slots - 1;
        let n = d.rules.primary[s];
        if first[s] != NONE && covered_with(d, n, |home| first[home]) {
            names.insert(n);
        }
    }
    names
}

fn covered_with(d: &Data, n: Op, at: impl FnOnce(Slot) -> Op) -> bool {
    if !d.has(n) {
        return false;
    }
    let spec = d.spec(n);
    let g = d.group(n);
    if !spec.high()
        || d.rules.backup_slots & (1 << spec.home) == 0
        || spec.workaholic
        || spec.dorm()
        || d.working(n)
        || g == 0
        || !d.group_resting(g)
    {
        return false;
    }
    let cover = at(spec.home);
    if !d.has(cover)
        || d.game().is_runner(cover)
        || d.claims.excluded.contains(cover)
        || !replacement(d, n, cover)
        || d.has_mood(n) && d.mood(n) >= spec.upper
        || d.complete(n)
    {
        return false;
    }
    d.plan.layers.iter().any(|layer| {
        layer.task.get(spec.home) == cover
            && !layer.task.cells().any(|(s, id)| !dorm(room(s)) && id == n)
    })
}

/// Return an isolated projection as evidence only when a missing bed blocks
/// this concrete departure. Other inadmissible arrangements return Ok(None).
#[allow(clippy::too_many_arguments)]
pub fn departure(
    d: &Data,
    plan: &Arrangement,
    explicit: u128,
    reserved: u128,
    pending: &[Task],
    repair_idle: bool,
    block: bool,
    displaced: &[Op],
) -> Result<Option<Arrangement>, Box<Blocked>> {
    let (retained_names, retained_slots) =
        beds::reservations_iter(d, pending.iter().filter(|t| t.retains()), NONE);
    let reserved = reserved | retained_slots;
    let mut required = IndexSet::new();
    let mut projection = None;
    let project = || d.project(&[plan], &Transitions::new());
    let mut slots = explicit;
    while slots != 0 {
        let s = slots.trailing_zeros() as usize;
        slots &= slots - 1;
        if s >= SLOTS || dorm(room(s)) {
            continue;
        }
        let n = d.rules.primary[s];
        let target = plan.get(s);
        if !d.has(n)
            || !d.spec(n).high()
            || d.spec(n).workaholic
            || d.spec(n).home != s
            || target == NONE
            || d.game().is_runner(target)
        {
            continue;
        }
        let p = projection.get_or_insert_with(project);
        if !replacement(p, n, target) || p.pos(n) != NONE || p.complete(n) && !p.free_excluded(n) {
            continue;
        }
        if d.pos(n) == s || covered(d, n) {
            required.insert(n);
        }
    }
    if repair_idle {
        for &n in d.order.iter() {
            if d.pos(n) == NONE
                && covered(d, n)
                && projection.get_or_insert_with(project).pos(n) == NONE
            {
                required.insert(n);
            }
        }
    }
    for &n in d.order.iter() {
        let s = d.pos(n);
        if !d.resting(n) || !d.dynamic_dorm(s, n) {
            continue;
        }
        let target = plan.get(s);
        if !matches!(target, NONE | CURRENT)
            && target != n
            && (d.free_excluded(n)
                || retained_names.contains(n)
                    && d.spec(n).high()
                    && !d.complete(n)
                    && (!d.has_mood(n) || d.mood(n) < d.spec(n).upper))
            && projection.get_or_insert_with(project).pos(n) == NONE
        {
            required.insert(n);
        }
    }
    for &n in displaced {
        if projection.get_or_insert_with(project).pos(n) == NONE {
            required.insert(n);
        }
    }
    if required.is_empty() {
        return Ok(Some(plan.clone()));
    }
    let names: Vec<_> = required.into_iter().collect();
    let mut p = projection.unwrap_or_else(project);
    let targets = plan
        .cells()
        .filter(|&(s, n)| dorm(room(s)) && n < CURRENT)
        .fold(0u128, |mask, (s, _)| mask | (1 << s));
    let groups: Vec<_> = names
        .iter()
        .map(|&n| p.group(n))
        .filter(|&g| g != 0)
        .collect::<IndexSet<_>>()
        .into_iter()
        .collect();
    let Some(admissions) = beds::assign_group(
        &mut p,
        &names,
        &groups,
        &Arrangement::default(),
        reserved | explicit | targets,
        &IndexMap::new(),
        &IndexMap::new(),
    ) else {
        return if block {
            Err(Box::new(Blocked {
                names,
                projection: p,
                explicit,
                reserved,
            }))
        } else {
            Ok(None)
        };
    };
    let mut combined = plan.clone();
    for b in admissions {
        combined.set(b.position, b.name, p.rules.sizes[room(b.position)])
    }
    let result = d.project(&[&combined], &Transitions::new());
    let optional: OpSet = beds::standby_candidates(&p, &names);
    if names.iter().any(|&n| {
        !optional.contains(n)
            && !result.resting(n)
            && (!result.complete(n) || result.free_excluded(n))
    }) {
        return Ok(None);
    }
    let mut slots = explicit;
    while slots != 0 {
        let s = slots.trailing_zeros() as usize;
        slots &= slots - 1;
        if combined.get(s) != plan.get(s) {
            return Ok(None);
        }
    }
    Ok(Some(combined))
}
