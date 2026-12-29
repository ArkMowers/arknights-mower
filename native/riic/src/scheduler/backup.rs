//! Conditional plans read observed scheduler state. Forecasts may change
//! positions but cannot deliver inventory, switch products or consume a trigger.
use super::{data::Data, requests};
use crate::{
    conditions::{Input, Selection, Worker},
    model::*,
};

impl Input for Data {
    #[inline]
    fn worker_room(&self, id: Op) -> Room {
        if self.has(id) {
            room(self.pos(id))
        } else {
            NONE
        }
    }
    #[inline]
    fn worker_current_mood(&self, id: Op) -> Option<f64> {
        if self.has(id) {
            Some(self.current_mood(id))
        } else {
            self.worker(id).current_mood
        }
    }
    fn worker(&self, id: Op) -> Worker<'_> {
        let index = |s| if s == NONE { -1 } else { (s % WIDTH) as i32 };
        if !self.has(id) {
            let mood = self
                .forecast_moods
                .as_ref()
                .and_then(|m| m.get(id))
                .copied()
                .filter(|m| m.is_finite())
                .unwrap_or(24.);
            return Worker {
                mood,
                current_mood: Some(mood),
                ..Worker::default()
            };
        }
        let op = self.spec(id);
        Worker {
            current_room: room(self.pos(id)),
            current_index: index(self.pos(id)),
            room: room(op.home),
            index: index(op.home),
            mood: self.obs(id).mood,
            current_mood: Some(self.current_mood(id)),
            upper_limit: op.upper,
            lower_limit: op.lower,
            group: self.plan.name(self.group(id)),
            workaholic: op.workaholic,
            exhaust_require: op.exhaust,
            rest_in_full: op.rest_full,
            operator_type: if op.high() { "high" } else { "low" },
            resting_priority: op.priority.as_str(),
        }
    }
    fn time(&self) -> f64 {
        hours(self.now)
    }
    fn party_time(&self) -> Option<i64> {
        self.party
    }
    fn inventory(&self) -> Option<[f64; 6]> {
        self.inventory
    }
    fn products(&self) -> Option<&[Product; ROOMS]> {
        Some(&self.products)
    }
    fn group_mood(&self, name: &str, maximum: bool) -> Result<f64, String> {
        let Some(g) = self.plan.group_names.get_index_of(name).filter(|&g| g != 0) else {
            return Err(format!("不存在的绑组：{name}"));
        };
        let mut present = false;
        let mut mood: Option<f64> = None;
        for &id in &self.rules.members[g] {
            if self.group(id) != g {
                continue;
            }
            present = true;
            if self.spec(id).anchor() {
                let x = self.current_mood(id);
                mood = Some(mood.map_or(x, |v| if maximum { v.max(x) } else { v.min(x) }));
            }
        }
        if !present {
            return Err(format!("不存在的绑组：{name}"));
        }
        mood.ok_or_else(|| format!("绑组内没有可统计心情的干员：{name}"))
    }
}

impl Data {
    pub fn select(&self) -> Result<Selection, String> {
        self.plan.conditions.select(self, self.selection)
    }
    pub fn swap(&self, selection: Selection) -> Result<Self, String> {
        let mut next = self.project(&[], &Default::default());
        next.change_rules(selection)?;
        requests::validate(&next)?;
        Ok(next)
    }
    pub fn explicit(&self, selection: Selection) -> u128 {
        let added = selection.plans & !self.selection.plans;
        self.plan
            .layers
            .iter()
            .enumerate()
            .filter(|(i, _)| added & (1u128 << i) != 0)
            .fold(0, |mask, (_, l)| mask | l.task.addressed())
    }
    pub fn converge(&self) -> Result<Option<Data>, String> {
        let mut selected = self.select()?;
        if selected == self.selection {
            return Ok(None);
        }
        let mut seen = smallvec::smallvec![self.selection];
        let seen: &mut smallvec::SmallVec<[Selection; 4]> = &mut seen;
        let mut next = self.clone();
        for _ in 0..64 {
            if next.selection == selected {
                return Ok(Some(next));
            }
            if seen.contains(&selected) {
                return Err("副表条件在内存演算中出现循环，保持切换前状态".into());
            }
            seen.push(selected);
            next.change_rules(selected)?;
            requests::validate(&next)?;
            selected = next.select()?;
        }
        Err("副表条件在 64 次演算内未收敛，保持切换前状态".into())
    }
}

use super::{
    data::{Bed, Transitions},
    dorm, ordinary,
    preview::{Preview, Proof},
    retention, shared,
    task::{T, Task},
};
use crate::{
    arrangement::{Arrangement, OpSet},
    matching::{ordered_match, seeded_match},
};

pub fn overlay(target: &mut Arrangement, source: &Arrangement, d: &Data) {
    for (r, row) in source.rows() {
        let len = d.rules.sizes[r];
        if len == 0 {
            continue;
        }
        let to = target.entry(r, len);
        for (i, &id) in row.iter().take(len).enumerate() {
            if id != CURRENT {
                if to.len() <= i {
                    to.resize(i + 1, CURRENT)
                }
                to[i] = id;
            }
        }
    }
}
pub fn merge(target: &mut Arrangement, source: &Arrangement, d: &Data) {
    let names: OpSet = source.names().collect();
    if !names.is_empty() {
        for (r, row) in &mut target.0 {
            for (i, id) in row.iter_mut().enumerate() {
                if names.contains(*id) && source.get(slot(*r, i)) != *id {
                    *id = CURRENT
                }
            }
        }
    }
    overlay(target, source, d)
}

/// Seed with the maximum matching of substitutes before adding the primary
/// return edges. A failed augmentation therefore changes no physical slots.
fn preserve(d: &Data, plan: &mut Arrangement, positions: &[Slot], old: &[Bed]) -> bool {
    let assigned: OpSet = plan.names().collect();
    let mut reserved = assigned.union(d.claims.reserved);
    let mut movable = 0u128;
    for (s, id) in plan.cells() {
        if id != CURRENT && d.at(s) != id {
            movable |= 1 << s
        }
    }
    let mut owners = OpSet::default();
    let mut options = Vec::new();
    let mut changes = Vec::new();
    for &s in positions {
        if !matches!(plan.get(s), CURRENT | NONE) || plan.row(room(s)).get(s % WIDTH) == Some(&NONE)
        {
            continue;
        }
        let id = d.rules.primary[s];
        if !d.has(id) {
            return false;
        }
        owners.insert(id);
        let current = d.at(s);
        if current == id {
            continue;
        }
        if d.claims.reserved_beds.contains_key(&s) {
            if current == NONE || !d.replacements(id).contains(&current) {
                return false;
            }
            reserved.insert(current);
            continue;
        }
        if dorm(room(s)) && d.group(id) != 0 && d.replacements(id).contains(&FREE) {
            if current == NONE {
                changes.push((s, FREE))
            }
            continue;
        }
        options.push((id, smallvec::SmallVec::<[Op; 8]>::new()));
        movable |= 1 << s;
    }
    if options.is_empty() && changes.is_empty() {
        return true;
    }
    let mut beds = [NONE; SLOTS];
    for b in old {
        if !b.group && b.name != NONE {
            beds[b.position] = b.name
        }
    }
    for (owner, choices) in &mut options {
        let id = *owner;
        let s = d.spec(id).home;
        let current = d.at(s);
        let mut candidates = if d.spec(id).multi() {
            let groups: smallvec::SmallVec<[Group; 4]> =
                shared::active_bindings(d, id, &Transitions::new()).collect();
            shared::replacement_iter(d, id, &groups).collect()
        } else {
            d.candidate_list(id)
        };
        if current != NONE
            && let Some(i) = candidates.iter().position(|&n| n == current)
        {
            candidates[..=i].rotate_right(1)
        }
        for cover in candidates {
            if !d.has(cover) {
                continue;
            }
            let pos = d.pos(cover);
            if pos == s && !assigned.contains(cover) {
                choices.push(cover);
                continue;
            }
            let spec = d.spec(cover);
            if reserved.contains(cover)
                || owners.contains(cover)
                || d.game().is_runner(cover)
                || d.claims.excluded.contains(cover)
                || d.claims.busy.contains(cover)
                || spec.high() && (!shared::same_primary(d, id, cover, None) || pos == spec.home)
                || d.replacement_exhausted(cover, id)
                || spec.rest_full && d.resting(cover) && d.current_mood(cover) < spec.upper
            {
                continue;
            }
            if pos != NONE
                && movable & (1 << pos) == 0
                && (d.dorm_replacement(cover, pos) || d.working(cover))
            {
                continue;
            }
            if beds[s] != NONE && beds[s] != cover {
                continue;
            }
            choices.push(cover);
        }
    }
    let seed = ordered_match(&options, true).expect("partial matching");
    for (owner, choices) in &mut options {
        let id = *owner;
        if !reserved.contains(id)
            && !d.claims.busy.contains(id)
            && (!d.spec(id).multi() || !shared::has_resting_binding(d, id, &Transitions::new()))
            && !d.claims.reserved_beds.contains_key(&d.pos(id))
            && !d.working(id)
            && beds[d.spec(id).home] == NONE
        {
            choices.push(id)
        }
    }
    let Some(matched) = seeded_match(&options, &seed) else {
        return false;
    };
    changes.extend(
        matched
            .into_iter()
            .map(|(id, cover)| (d.spec(id).home, cover)),
    );
    for (s, id) in changes {
        if d.at(s) != id {
            plan.set(s, id, d.rules.sizes[room(s)])
        }
    }
    true
}
fn preserve_joins(
    d: &Data,
    plan: &mut Arrangement,
    positions: &[Slot],
    old: &[Bed],
    joining: OpSet,
    tasks: &[Task],
    protected: OpSet,
) -> bool {
    if joining.is_empty() {
        return preserve(d, plan, positions, old);
    }
    let (names, mut slots) = dorm::reservations_iter(
        d,
        tasks.iter().filter(|t| t.kind != T::On || t.locked),
        NONE,
    );
    let explicit: OpSet = plan.names().collect();
    for (s, id) in plan.cells() {
        if dorm(room(s)) && id != CURRENT {
            slots |= 1 << s
        }
    }
    let mut projected = d.project(&[], &Transitions::new());
    projected.claims_mut().reserved = projected.claims.reserved.union(names).union(protected);
    let mut pending = plan.clone();
    if !preserve(&projected, &mut pending, positions, old) {
        return false;
    }
    let mut view = projected.project(&[&pending], &Transitions::new());
    let mut missing: Vec<_> = joining
        .ids()
        .filter(|&id| {
            let g = view.group(id);
            g != 0
                && view.group_resting(g)
                && !explicit.contains(id)
                && view.bed_index(id).is_none()
                && !(view.pos(id) == NONE
                    && view.obs(id).stamp.is_some()
                    && view.obs(id).mood >= view.spec(id).upper)
        })
        .collect();
    missing.sort_by_key(|&id| d.game().id(id));
    if missing
        .iter()
        .any(|&id| names.contains(id) || slots & (1 << view.spec(id).home) != 0)
    {
        return false;
    }
    if !missing.is_empty() {
        view.claims_mut().busy = view.claims.busy.union(protected);
        let mut assigned = pending.names().collect();
        let options = ordinary::Options {
            request_names: Some(&[]),
            slots,
            ..Default::default()
        };
        if !ordinary::get_resting_plan(&mut view, &missing, &mut assigned, &mut pending, &options) {
            return false;
        }
        for b in &view.beds {
            if missing.contains(&b.name) {
                pending.set(b.position, b.name, d.rules.sizes[room(b.position)])
            }
        }
    }
    *plan = pending;
    true
}

fn same_beds(a: &Data, b: &Data) -> bool {
    if a.rules.dorm_order != b.rules.dorm_order || a.rules.beds != b.rules.beds {
        return false;
    }
    a.beds
        .iter()
        .zip(&b.beds)
        .take(a.rules.beds.len())
        .all(|(x, y)| {
            let s = x.position;
            let id = a.rules.primary[s];
            x.name == y.name
                && id == b.rules.primary[s]
                && a.group(id) == b.group(id)
                && a.effective_free(x, &[], &[]) == b.effective_free(y, &[], &[])
        })
}
#[allow(clippy::too_many_arguments)]
pub fn transition(
    old: &Data,
    next: &mut Data,
    original: u128,
    conditions: u128,
    recovery: &Data,
    pending: &[Task],
    intent: &Arrangement,
) -> Result<Arrangement, Preview> {
    let mut plan = Arrangement::default();
    let mut entry = Arrangement::default();
    let mut group_positions = 0u128;
    let mut replace = Vec::new();
    let mut joining = OpSet::default();
    let protected = old.claims.busy.union(next.claims.busy);
    let layers = &old.plan.layers;
    let restored = layers
        .iter()
        .enumerate()
        .filter(|(i, _)| original & !conditions & (1u128 << i) != 0)
        .fold(0u128, |mask, (_, l)| mask | l.task.addressed());
    for r in 0..ROOMS {
        for i in 0..next.rules.sizes[r] {
            let s = slot(r, i);
            let id = next.rules.primary[s];
            if id >= CURRENT {
                continue;
            }
            let prior = old.rules.primary[s];
            let spec = next.spec(id);
            if prior == id
                && old.group(id) == next.group(id)
                && old.replacements(id) == next.replacements(id)
                && old.spec(id).bindings == spec.bindings
                && (restored & (1 << s) == 0 || next.working(id))
            {
                continue;
            }
            let g = next.group(id);
            if (!old.spec(id).high() || old.group(id) != g)
                && spec.anchor()
                && g != 0
                && next.group_resting(g)
                && !next.working(id)
                && !protected.contains(id)
            {
                replace.push(s);
                joining.insert(id);
                continue;
            }
            let original_spec = old.spec(id);
            let from = room(original_spec.home);
            let same = from == r
                || from != NONE && next.plan.layout.kinds[from] == next.plan.layout.kinds[r];
            let actual = next.at(s);
            if original_spec.high()
                && (prior == id || !next.working(id))
                && (prior == id || !dorm(r))
                && (actual != NONE || next.pos(id) != NONE || next.obs(id).stamp.is_some())
                && old.group(id) == g
                && same
                && original_spec
                    .bindings
                    .iter()
                    .map(|b| b.group)
                    .eq(spec.bindings.iter().map(|b| b.group))
            {
                replace.push(s);
                continue;
            }
            if dorm(r) && g != 0 {
                group_positions |= 1 << s;
                continue;
            }
            let relocating = original_spec.high()
                && next.working(id)
                && original_spec.home != s
                && !protected.contains(id);
            if actual != NONE
                && (actual == id
                    || !relocating
                        && next.replacements(id).contains(&actual)
                        && !next.claims.excluded.contains(actual))
            {
                continue;
            }
            plan.set(s, id, next.rules.sizes[r]);
        }
    }
    for (i, l) in layers.iter().enumerate() {
        if original & !conditions & (1u128 << i) == 0 {
            continue;
        }
        for (s, id) in l.task.cells() {
            if id != CURRENT && next.rules.primary[s] != NONE && !replace.contains(&s) {
                plan.set(s, next.rules.primary[s], next.rules.sizes[room(s)])
            }
        }
    }
    for (i, l) in layers.iter().enumerate() {
        if conditions & !original & (1u128 << i) == 0 {
            continue;
        }
        for (r, row) in l.task.rows() {
            if row.len() > next.rules.sizes[r]
                && row[next.rules.sizes[r]..].iter().any(|&id| id != CURRENT)
            {
                return Err(Preview::Invalid(format!(
                    "副表任务超出房间岗位范围：{}",
                    ROOM_IDS[r]
                )));
            }
        }
        overlay(&mut plan, &l.task, next);
        overlay(&mut entry, &l.task, next);
        group_positions &= !l.task.addressed()
    }
    let mut shifts = shared::transitions(next, intent);
    shifts.extend(shared::transitions(next, &entry));
    if group_positions != 0 {
        dorm::correct_group_dorms(next, &mut plan, Some(group_positions))
    }
    if !preserve_joins(
        next,
        &mut plan,
        &replace,
        &recovery.beds,
        joining,
        pending,
        protected,
    ) {
        return Err(Preview::Blocked(
            "副表替班或恢复床位不可用，暂缓切表".into(),
        ));
    }
    let explicit = plan.names().chain(intent.names()).collect();
    let reorder = recovery.rules.dorm_order != next.rules.dorm_order;
    let mut reserved: OpSet = plan.names().collect();
    let mut slots = plan.addressed();
    if !same_beds(recovery, next) {
        let mut migration = next.project(&[&plan], &shifts);
        if reorder {
            let (names, locked) = dorm::reservations_iter(
                next,
                pending.iter().filter(|t| retention::protected(t)),
                NONE,
            );
            reserved = reserved.union(names);
            slots |= locked;
        }
        let moves = dorm::rebalance(
            &mut migration,
            &recovery.beds[..recovery.rules.beds.len()],
            reserved,
            slots,
            reorder,
        )
        .map_err(Preview::Blocked)?;
        let count = next.rules.beds.len();
        next.beds[..count].copy_from_slice(&migration.beds[..count]);
        merge(&mut plan, &moves, next)
    }
    for (r, row) in &mut plan.0 {
        if dorm(*r) {
            for (i, id) in row.iter_mut().enumerate() {
                if *id < CURRENT
                    && next.complete(*id)
                    && !next.free_excluded(*id)
                    && next.at(slot(*r, i)) != *id
                {
                    *id = CURRENT
                }
            }
        }
    }
    let changed = original != conditions || old.selection.groups != next.selection.groups;
    if changed {
        plan = retention::reconcile(old, next, plan, pending, explicit, &shifts).map_err(
            |mut e| {
                if let Preview::Retention { proof, .. } = &mut e {
                    *proof = Some(Box::new(Proof {
                        rules: next.clone(),
                        intent: intent.clone(),
                    }));
                }
                e
            },
        )?;
    }
    if changed || reorder {
        let reallocating = if reorder {
            recovery
                .beds
                .iter()
                .filter(|b| !b.group)
                .map(|b| b.name)
                .collect()
        } else {
            OpSet::default()
        };
        plan = dorm::isolate(next, plan, slots, reserved, reallocating);
    }
    plan.strip();
    Ok(plan)
}
pub fn merge_refresh(a: (bool, bool, u32), b: (bool, bool, u32)) -> (bool, bool, u32) {
    (
        a.0 || b.0,
        a.1 || b.1,
        if a.1 && a.2 == 0 || b.1 && b.2 == 0 {
            0
        } else {
            a.2 | b.2
        },
    )
}
pub fn admission(d: &mut Data, task: &Task, id: Op, old: Slot) {
    for (s, n) in task.plan.cells() {
        if id != n || !dorm(room(s)) {
            continue;
        }
        let ordinary = task.fill_plan.get(s);
        if matches!(task.kind, T::Fill | T::Release)
            || task.fill_plan.contains(id)
            || ordinary == id
            || ordinary == FREE
            || task.simple_fill
        {
            if old != s && !dorm(room(old)) && !d.spec(id).high() && d.dynamic_dorm(s, NONE) {
                d.obs_mut(id).temporary = true
            }
        } else if matches!(task.kind, T::Off | T::Exhaust) {
            d.obs_mut(id).temporary = false
        }
    }
}

pub fn inherit(task: &mut Task, previous: &[Task]) {
    for t in previous {
        for (&id, &flags) in &t.refresh_rules {
            let old = task.refresh_rules.get(&id).copied().unwrap_or_default();
            task.refresh_rules.insert(id, merge_refresh(flags, old));
        }
    }
}
pub fn capture(t: &mut Task, old: &Data, next: &Data) {
    if t.plan.is_empty() {
        return;
    }
    let spec = |d: &Data, id: Op| {
        let s = d.spec(id);
        (
            s.refresh_drained,
            d.has(id) && s.refresh_trading,
            if d.has(id) { s.refresh_rooms } else { 0 },
        )
    };
    for &id in next.order.iter() {
        let before = spec(old, id);
        if before != spec(next, id) {
            let previous = t.refresh_rules.get(&id).copied().unwrap_or_default();
            t.refresh_rules.insert(id, merge_refresh(before, previous));
        }
    }
}
