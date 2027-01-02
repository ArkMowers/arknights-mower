//! Microsecond task times are independent of the floating-point integration
//! tolerance. An identity survives retention and is distinct from plan equality.
use super::data::Transitions;
use crate::{
    arrangement::{Arrangement, OpSet},
    catalog::GameData,
    model::*,
    plan::Request,
};
use indexmap::IndexMap;
use smallvec::SmallVec;
use std::{
    ops::{Deref, DerefMut},
    sync::{
        Arc, LazyLock,
        atomic::{AtomicUsize, Ordering},
    },
};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum T {
    RunOrder,
    SwitchProduct,
    Fia,
    Off,
    On,
    Exhaust,
    Correction,
    Party,
    Clue,
    Mall,
    #[default]
    Empty,
    Recruit,
    Skland,
    Reorder,
    Release,
    Fill,
    Refresh,
    Upgrade,
    Support,
    Depot,
    Workshop,
    Furniture,
}
impl T {
    pub fn run(self) -> bool {
        matches!(self, T::RunOrder | T::Refresh)
    }
    pub fn key(self) -> &'static str {
        match self {
            T::RunOrder => "RUN_ORDER",
            T::SwitchProduct => "SWITCH_PRODUCT",
            T::Fia => "FIAMMETTA",
            T::Off => "SHIFT_OFF",
            T::On => "SHIFT_ON",
            T::Exhaust => "EXHAUST_OFF",
            T::Correction => "SELF_CORRECTION",
            T::Party => "CLUE_PARTY",
            T::Clue => "CLUE",
            T::Mall => "MAA_MALL",
            T::Empty => "NOT_SPECIFIC",
            T::Recruit => "RECRUIT",
            T::Skland => "SKLAND",
            T::Reorder => "RE_ORDER",
            T::Release => "RELEASE_DORM",
            T::Fill => "FILL_DORM",
            T::Refresh => "REFRESH_TIME",
            T::Upgrade => "SKILL_UPGRADE",
            T::Support => "SWAP_SUPPORT",
            T::Depot => "DEPOT",
            T::Workshop => "WORKSHOP",
            T::Furniture => "FURNITURE",
        }
    }
    pub fn display(self) -> &'static str {
        match self {
            T::RunOrder => "跑单",
            T::SwitchProduct => "切换产物/订单",
            T::Fia => "肥鸭",
            T::Off => "下班",
            T::On => "上班",
            T::Exhaust => "用尽下班",
            T::Correction => "纠错",
            T::Party => "趴体",
            T::Clue => "线索任务",
            T::Mall => "MAA信用购物",
            T::Empty => "空任务",
            T::Recruit => "公招",
            T::Skland => "森空岛签到",
            T::Reorder => "宿舍排序",
            T::Release => "释放宿舍空位",
            T::Fill => "宿舍补位",
            T::Refresh => "强制刷新任务时间",
            T::Upgrade => "技能专精",
            T::Support => "换协助位",
            T::Depot => "仓库扫描",
            T::Workshop => "加工材料",
            T::Furniture => "分解所有重复家具",
        }
    }
}
#[derive(Clone, Debug, Default)]
pub struct Failure {
    pub snapshot: Option<crate::engine::failure::Snapshot>,
    pub resource: bool,
    pub free_selection: Option<Room>,
    pub reason: String,
    pub rooms: Vec<Room>,
    pub names: Vec<Op>,
    pub intent: String,
    pub evidence: Vec<u64>,
    pub dependencies: Vec<u64>,
}
#[derive(Clone, Debug)]
pub struct Task {
    pub id: usize,
    pub time: i64,
    pub kind: T,
    pub plan: Arrangement,
    pub metadata: String,
    pub request: Option<Request>,
    pub adjusted: bool,
    pub strict: bool,
    pub limit: Option<f64>,
    pub failure: Option<ArcFailure>,
    pub retained: bool,
    pub derived: bool,
    pub initial: bool,
    pub backup_active: bool,
    pub started: bool,
    pub locked: bool,
    // A single unmerged release also remembers its original deadline.
    // It does not need the allocation for the rest of the continuation.
    pub release_start: Option<i64>,
    // The slot may be retargeted during dispatch. Only the single resident
    // is stable, and a merged release always uses its explicit target map.
    release_owner: Option<std::num::NonZeroU16>,
    pub release_targets: Option<Arc<ReleaseTargets>>,
    extra: Option<Arc<Details>>,
}
pub type ArcFailure = std::sync::Arc<Failure>;
#[derive(Clone, Debug)]
pub(crate) struct DormProposal {
    pub(crate) plan: Arrangement,
    pub(crate) origins: Vec<Op>,
    pub(crate) members: Vec<Op>,
    pub(crate) sleepers: Vec<Op>,
}

/// Most scheduled tasks only need a deadline and an arrangement. Allocate
/// the continuation state when a task actually picks up a dependency.
#[derive(Clone, Debug, Default)]
pub struct Details {
    pub(crate) dorm_proposal: Option<Box<DormProposal>>,
    pub order_due: Option<i64>,
    pub wake_only: bool,
    pub collect_only: bool,
    pub fia_target: Option<Op>,
    pub fia_return: Option<i64>,
    pub fia_confirmed: bool,
    pub fia_queued: bool,
    pub fia_restore: bool,
    pub return_names: Option<Vec<Op>>,
    pub working_check: Option<(Slot, Op, Op)>,
    pub working_source: Option<std::sync::Arc<super::snapshot::Snapshot>>,
    pub skip_dorm: bool,
    pub preview_veto: Option<(u128, Vec<Op>)>,
    pub retention_wait: Option<Vec<Op>>,
    pub released: Vec<Op>,
    pub admissions: Vec<Op>,
    pub empty_slots: IndexMap<Slot, Op>,
    pub shifts: Transitions,
    pub coordination: bool,
    pub exhaust_support: bool,
    pub requests: Vec<Op>,
    pub completed: Vec<Op>,
    pub admission_plan: Option<Arrangement>,
    pub(crate) completed_moves: Option<Box<Arrangement>>,
    pub urgent_requests: Vec<Op>,
    pub urgent_support: Vec<Op>,
    pub urgent_names: Vec<Op>,
    pub urgent_slots: u128,
    pub preferred_restore: bool,
    pub dependency_wait: bool,
    pub refresh_rules: IndexMap<Op, (bool, bool, u32)>,
    pub explicit: u128,
    pub backup_group: Option<u128>,
    pub intent: Option<Arrangement>,
    pub conditions: Option<u128>,
    pub fill_plan: Arrangement,
    pub simple_fill: bool,
    pub retry_due: Option<i64>,
    pub recovery_restore: Vec<Op>,
    pub retry_room: Option<Room>,
    pub retry_count: usize,
    pub residents: Vec<Op>,
    pub idle_names: IndexMap<Room, Vec<Op>>,
    pub idle_groups: IndexMap<Group, Vec<Op>>,
    pub limit_attempted: bool,
    pub limit_source: Option<(Option<i64>, f64, bool)>,
    pub limit_deadline: Option<i64>,
    pub advance_swap: bool,
    pub lock_names: OpSet,
    pub lock_slots: u128,
}
impl Deref for Task {
    type Target = Details;
    fn deref(&self) -> &Details {
        static EMPTY: LazyLock<Details> = LazyLock::new(Details::default);
        self.extra.as_deref().unwrap_or(&EMPTY)
    }
}
impl DerefMut for Task {
    fn deref_mut(&mut self) -> &mut Details {
        Arc::make_mut(self.extra.get_or_insert_with(Arc::default))
    }
}
impl Task {
    pub fn new(kind: T, time: i64) -> Self {
        static IDS: AtomicUsize = AtomicUsize::new(1);
        Self {
            id: IDS.fetch_add(1, Ordering::Relaxed),
            time,
            kind,
            plan: Arrangement::default(),
            metadata: String::new(),
            request: None,
            adjusted: false,
            strict: false,
            limit: None,
            failure: None,
            retained: false,
            derived: false,
            initial: false,
            backup_active: false,
            started: false,
            locked: false,
            release_start: None,
            release_owner: None,
            release_targets: None,
            extra: None,
        }
    }
    pub fn with_plan(mut self, plan: Arrangement) -> Self {
        self.plan = plan;
        self
    }
    pub fn meta(mut self, text: impl Into<String>) -> Self {
        self.metadata = text.into();
        self
    }
    pub(super) fn release(game: &GameData, owner: Op, due: i64, edit: Arrangement) -> Self {
        const { assert!(OpSet::LIMIT <= u16::MAX as usize) }
        let mut task = Self::new(T::Release, due)
            .with_plan(edit)
            .meta(game.id(owner));
        task.release_owner = std::num::NonZeroU16::new((owner + 1) as u16);
        task
    }
    fn resident(&self, game: &GameData) -> Option<Op> {
        self.release_owner
            .map(|n| usize::from(n.get()) - 1)
            .filter(|&id| game.id(id) == self.metadata)
            .or_else(|| game.resolve(&self.metadata))
    }
    pub fn is_plain(&self) -> bool {
        self.extra.is_none() && self.release_start.is_none() && self.release_targets.is_none()
    }
    pub fn retains(&self) -> bool {
        self.failure.is_some() || self.retained
    }
    pub fn equals(&self, other: &Task) -> bool {
        self.kind == other.kind
            && self.time.abs_diff(other.time) < 1_500_000
            && self.plan.equivalent(&other.plan)
    }
    pub fn targets(&self, game: &GameData) -> ReleaseTargets {
        let mut targets = ReleaseTargets::default();
        if self.kind == T::Release {
            if let Some(old) = &self.release_targets {
                for &(op, s) in &old.0 {
                    if self.plan.get(s) == FREE {
                        targets.0.push((op, s));
                    }
                }
            } else {
                let mut free = self
                    .plan
                    .cells()
                    .filter_map(|(s, id)| (id == FREE).then_some(s));
                if let Some(s) = free.next()
                    && free.next().is_none()
                    && let Some(id) = self.resident(game)
                {
                    targets.0.push((id, s));
                }
            }
        }
        targets
    }
    pub fn remove_release(&mut self, game: &GameData, op: Op) {
        let mut targets = self.targets(game);
        if let Some(i) = targets.0.iter().position(|&(n, _)| n == op) {
            let (_, s) = targets.0.remove(i);
            self.plan.set(s, CURRENT, 0);
            let r = room(s);
            if self.plan.row(r).iter().all(|&n| n == CURRENT) {
                self.plan.remove(r);
            }
        }
        self.set_targets(game, targets);
    }

    pub(crate) fn set_targets(&mut self, game: &GameData, targets: ReleaseTargets) {
        self.metadata.clear();
        self.metadata
            .reserve(targets.keys().map(|&id| game.id(id).len() + 1).sum());
        for (i, &n) in targets.keys().enumerate() {
            if i > 0 {
                self.metadata.push(',');
            }
            self.metadata.push_str(game.id(n));
        }
        if let Some(saved) = self.release_targets.as_mut().and_then(Arc::get_mut) {
            *saved = targets;
        } else {
            self.release_targets = Some(Arc::new(targets));
        }
    }
}

/// A room has at most WIDTH beds. Keep the ordered snapshot independent of
/// the editable plan and spill only for releases spanning multiple rooms.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct ReleaseTargets(SmallVec<[(Op, Slot); WIDTH]>);

impl ReleaseTargets {
    pub(crate) fn insert(&mut self, id: Op, slot: Slot) {
        if let Some(old) = self.0.iter_mut().find(|(n, _)| *n == id) {
            old.1 = slot;
        } else {
            self.0.push((id, slot));
        }
    }
    pub fn keys(&self) -> impl Iterator<Item = &Op> {
        self.0.iter().map(|(n, _)| n)
    }
    pub fn iter(&self) -> impl Iterator<Item = (&Op, &Slot)> {
        self.0.iter().map(|(n, s)| (n, s))
    }
    pub fn into_keys(self) -> impl Iterator<Item = Op> {
        self.into_iter().map(|(n, _)| n)
    }
    pub fn get(&self, id: &Op) -> Option<&Slot> {
        self.0.iter().find_map(|(n, s)| (n == id).then_some(s))
    }
    pub fn contains_key(&self, id: &Op) -> bool {
        self.get(id).is_some()
    }
    pub fn len(&self) -> usize {
        self.0.len()
    }
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
    pub(super) fn resident(&self, slot: Slot) -> Option<Op> {
        self.0.iter().find_map(|&(n, s)| (s == slot).then_some(n))
    }
    pub(super) fn retain_free(&mut self, plan: &Arrangement) {
        self.0.retain(|&mut (_, s)| plan.get(s) == FREE)
    }
}

impl IntoIterator for ReleaseTargets {
    type Item = (Op, Slot);
    type IntoIter = smallvec::IntoIter<[(Op, Slot); WIDTH]>;
    fn into_iter(self) -> Self::IntoIter {
        self.0.into_iter()
    }
}

impl FromIterator<(Op, Slot)> for ReleaseTargets {
    fn from_iter<I: IntoIterator<Item = (Op, Slot)>>(iter: I) -> Self {
        let mut targets = Self::default();
        for (n, s) in iter {
            targets.insert(n, s);
        }
        targets
    }
}

pub fn sort(tasks: &mut [Task]) {
    tasks.sort_by_key(|x| (x.failure.is_some(), x.time))
}
pub fn find(tasks: &[Task], filter: impl Fn(&Task) -> bool) -> Option<&Task> {
    tasks.iter().find(|t| t.failure.is_none() && filter(t))
}
pub fn consume(tasks: &mut Vec<Task>, id: usize) {
    tasks.retain(|x| x.id != id)
}
pub fn remove_derived(tasks: &mut Vec<Task>) {
    tasks.retain(|t| {
        t.request.is_some()
            || t.retains()
            || t.backup_active
            || !matches!(t.kind, T::On | T::Release)
    })
}
pub fn fallback(tasks: &mut Vec<Task>, now: i64, adjust: bool) -> bool {
    let due = now + 150 * MINUTE;
    if find(tasks, |t| (adjust || !t.kind.run()) && t.time < due).is_some()
        || !adjust && tasks.iter().any(|t| !t.kind.run() && t.time == due)
    {
        return false;
    }
    tasks.push(Task::new(T::Empty, due));
    true
}

/// Priority window shared by a pending dorm fill and the shift cycle probe.
pub(super) fn priority_near_fill(
    tasks: &[Task],
    now: i64,
    fill_time: i64,
    adjust_for_run_orders: bool,
) -> bool {
    tasks.iter().any(|other| {
        (other.kind == T::Support || adjust_for_run_orders && other.kind == T::RunOrder)
            && other.time <= now + 10 * MINUTE
            && (fill_time <= now || fill_time <= other.time)
    })
}

/// The income simulator schedules ordinary dorm fills with ideal order insertions.
pub fn simplify_fill(task: &mut Task, tasks: &[Task], now: i64) {
    if task.kind != T::Fill || task.simple_fill || !task.recovery_restore.is_empty() {
        return;
    }
    if !priority_near_fill(tasks, now, task.time, false) {
        return;
    }
    if !task.fill_plan.is_empty() {
        let mut plan = task.fill_plan.clone();
        plan.0.retain(|(r, _)| task.plan.has(*r));
        task.plan = plan;
    }
    task.simple_fill = true;
}
fn duration(task: &Task) -> i64 {
    if matches!(
        task.kind,
        T::Off | T::On | T::Reorder | T::Release | T::Fill | T::Empty
    ) && !task.plan.is_empty()
        && task.plan.rows().all(|(r, _)| dorm(r))
    {
        return task.plan.len() as i64 * 90 * SECOND;
    }
    if task.kind == T::Furniture {
        return 31 * MINUTE;
    }
    let min = if matches!(task.kind, T::Fia | T::Party) {
        3 * MINUTE
    } else {
        MINUTE
    };
    let ordinary = min.max(45 * SECOND * task.plan.len() as i64);
    if task.kind == T::Off {
        2 * ordinary
    } else {
        ordinary
    }
}
fn room_key(t: &Task) -> Vec<&'static str> {
    let mut names: Vec<_> = t.plan.rows().map(|(r, _)| ROOM_IDS[r]).collect();
    names.sort_unstable();
    names
}
pub fn protect_tasks(tasks: &mut [Task], now: i64) {
    if tasks.iter().any(|t| t.strict && !t.plan.is_empty()) {
        let mut blocks: Vec<_> = tasks
            .iter()
            .filter(|t| !t.strict && !t.kind.run())
            .map(|t| (t.time, duration(t)))
            .collect();
        blocks.sort_by_key(|&(t, _)| std::cmp::Reverse(t));
        let mut strict: Vec<_> = tasks
            .iter_mut()
            .filter(|t| t.strict && !t.plan.is_empty())
            .collect();
        strict.sort_by(|a, b| {
            b.limit_deadline
                .unwrap_or(b.time)
                .cmp(&a.limit_deadline.unwrap_or(a.time))
                .then_with(|| b.metadata.cmp(&a.metadata))
                .then_with(|| room_key(b).cmp(&room_key(a)))
        });
        let mut next = i64::MAX;
        for task in strict {
            let time = task.time;
            let end = *task.limit_deadline.get_or_insert(time);
            let cost = task.plan.len() as i64 * 90 * SECOND;
            let mut start = time.min(end.min(next) - cost);
            for &(t, d) in &blocks {
                if start <= now.max(t) + d && now.max(start) + cost >= t {
                    start = start.min(t - cost - SECOND)
                }
            }
            task.time = start;
            next = start;
        }
    }
    tasks.sort_by_key(|t| t.time)
}
/// The active batch has at most one release per room. Match the forward
/// room order of a flushed chunk after the reverse deadline scan.
fn flush(rooms: &mut [Task], latest: i64) {
    rooms.sort_unstable_by_key(|t| t.plan.0[0].0);
    for t in rooms {
        t.release_start.get_or_insert(t.time);
        t.time = latest;
    }
}

pub(super) fn ordinary_release(t: &Task, game: &GameData) -> Option<ReleaseTargets> {
    if t.kind != T::Release || t.strict || t.locked || t.plan.len() != 1 {
        return None;
    }
    let (r, row) = &t.plan.0[0];
    let mut vacancies = 0;
    let mut vacant = NONE;
    for (i, &id) in row.iter().enumerate() {
        match id {
            FREE => {
                vacancies += 1;
                vacant = slot(*r, i);
            }
            CURRENT => {}
            _ => return None,
        }
    }
    if t.release_targets.is_none() {
        if vacancies != 1 {
            return None;
        }
        return Some(ReleaseTargets(smallvec::smallvec![(
            t.resident(game)?,
            vacant
        )]));
    }
    let targets = t.targets(game);
    (vacancies > 0 && targets.len() == vacancies).then_some(targets)
}

/// Compact surviving tasks against the end, leaving the removed prefix
/// for the caller to drop. Orders are transparent to the release window.
fn merge_pending(tasks: &mut [Task], interval: f64, game: &GameData) -> usize {
    if !tasks.iter().any(|t| t.kind == T::Release && !t.strict) {
        tasks.sort_by_key(|t| (t.time, t.kind.run()));
        return 0;
    }
    tasks.sort_by_key(|t| (t.kind.run(), t.time));
    let pending = tasks.partition_point(|t| !t.kind.run());
    let gap = us(interval / 60.);
    let mut head = pending;
    let mut end = pending;
    let mut latest = 0;
    for i in (0..pending).rev() {
        let t = &tasks[i];
        let Some(mut incoming) = ordinary_release(t, game) else {
            flush(&mut tasks[head..end], latest);
            head -= 1;
            tasks.swap(head, i);
            end = head;
            continue;
        };
        let start = t.release_start.unwrap_or(t.time);
        let r = t.plan.0[0].0;
        let expired = head != end && latest != start && latest - start >= gap;
        if head != end
            && !expired
            && let Some(current) = tasks[head..end].iter().position(|old| old.plan.has(r))
        {
            let existing = tasks[head + current].targets(game);
            if !incoming
                .0
                .iter()
                .any(|&(n, s)| existing.contains_key(&n) || existing.resident(s).is_some())
            {
                let (earlier, batch) = tasks.split_at_mut(head);
                let old = &mut batch[current];
                for (s, op) in earlier[i].plan.cells() {
                    if op == FREE {
                        old.plan.set(s, op, 0);
                    }
                }
                incoming.0.extend(existing);
                old.set_targets(game, incoming);
                old.release_start = Some(start.min(old.release_start.unwrap_or(old.time)));
                continue;
            }
            // A repeated resident or bed closes the entire batch.
            flush(&mut tasks[head..end], latest);
            end = head;
        } else if expired {
            flush(&mut tasks[head..end], latest);
            end = head;
        }
        if head == end {
            latest = tasks[i].time;
        }
        head -= 1;
        tasks.swap(head, i);
    }
    flush(&mut tasks[head..end], latest);
    if pending != tasks.len() {
        // Stable sort keeps roster work before orders at the same deadline.
        tasks[head..].sort_by_key(|t| t.time);
    }
    head
}

pub fn merge_releases(tasks: &mut Vec<Task>, interval: f64, game: &GameData) {
    let removed = merge_pending(tasks, interval, game);
    tasks.drain(..removed);
}

pub fn schedule(data: &super::data::Data, tasks: &mut Vec<Task>) {
    schedule_with_interval(data, tasks, data.plan.advanced.merge_interval)
}
pub fn schedule_with_interval(data: &super::data::Data, tasks: &mut Vec<Task>, interval: f64) {
    if tasks.iter().any(|t| t.failure.is_some()) {
        tasks.sort_by_key(|t| t.failure.is_some());
    }
    let end = tasks.partition_point(|t| t.failure.is_none());
    let removed = merge_pending(&mut tasks[..end], interval, data.game());
    protect_tasks(&mut tasks[removed..end], data.now);
    tasks.drain(..removed);
}

#[cfg(test)]
mod tests;
