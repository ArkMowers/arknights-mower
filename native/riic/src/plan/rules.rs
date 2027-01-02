use super::{Binding, Limits, Plan, Policy, Seat, drone_room};
use crate::arrangement::{Arrangement, OpSet};
use crate::model::{
    CURRENT, DORM, FACTORY, FREE, Group, Kind, NONE, OUTPUT, Op, Product, ROOM_IDS, ROOMS, Room,
    SLOTS, Slot, TRAIN, WIDTH, dorm, room, slot,
};
use std::sync::Arc;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Priority {
    High,
    #[default]
    Low,
    Standby,
}

impl Priority {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::High => "high",
            Self::Low => "low",
            Self::Standby => "standby",
        }
    }
}

/// The scheduling limits can differ from the integrator's breakpoints. In
/// particular, a personal limit affects a return without creating a skill event.
#[derive(Clone, Debug)]
pub struct Spec {
    pub home: Slot,
    pub bindings: Arc<[Binding]>,
    pub group: Group,
    pub shift_group: Group,
    pub priority: Priority,
    pub workaholic: bool,
    pub exhaust: bool,
    pub rest_full: bool,
    pub limit: bool,
    pub custom_limit: bool,
    pub workshop: bool,
    pub primary_priority: usize,
    pub low: bool,
    pub preferred: bool,
    pub standby_list: bool,
    pub excluded_free: bool,
    pub blacklisted: bool,
    pub refresh_drained: bool,
    pub refresh_trading: bool,
    pub refresh_rooms: u32,
    pub permanent: bool,
    pub lower: f64,
    pub upper: f64,
    pub event_lower: f64,
    pub event_upper: f64,
    pub event_threshold: f64,
}

impl Spec {
    pub fn high(&self) -> bool {
        self.home != NONE
    }
    pub fn dorm(&self) -> bool {
        dorm(room(self.home))
    }
    pub fn multi(&self) -> bool {
        self.bindings.len() > 1
    }
    pub fn independent(&self) -> bool {
        self.multi() && !self.dorm() && self.bindings.iter().any(|b| b.group == 0)
    }
    pub fn candidates(&self, group: Group) -> &[Op] {
        if !self.multi() {
            return self
                .bindings
                .first()
                .map_or(&[], |b| b.candidates.as_slice());
        }
        self.bindings
            .iter()
            .find(|b| b.group == group)
            .map_or(&[], |b| &b.candidates)
    }
    pub fn anchor(&self) -> bool {
        self.high()
            && (!self.multi() || self.shift_group != 0)
            && !self.dorm()
            && !self.workaholic
            && !self.standby()
    }
    pub fn standby(&self) -> bool {
        self.priority == Priority::Standby
    }
    pub fn bound(&self, g: Group) -> bool {
        self.bindings.iter().any(|b| b.group == g)
    }
    pub fn request_group(&self) -> Group {
        if self.anchor() { self.group } else { 0 }
    }
    pub fn threshold(&self, p: &Plan, group: Group) -> f64 {
        if group > 0 && (!self.multi() || self.shift_group != 0) {
            p.thresholds[group]
        } else {
            p.advanced.resting_threshold
        }
    }
    pub fn shift_at(&self, work: f64) -> f64 {
        if self.exhaust {
            self.event_lower + f64::min(2., 0.25 + work * 0.5)
        } else {
            self.event_threshold.min(self.event_upper - 2.)
        }
    }
}

#[derive(Debug)]
pub struct Rules {
    pub active: u128,
    pub primary: [Op; SLOTS],
    pub sizes: [usize; ROOMS],
    pub runners: [Op; SLOTS],
    pub products: [Product; ROOMS],
    pub drone_room: Room,
    pub drone_limit: usize,
    pub free_room: bool,
    pub workers: Vec<Spec>,
    pub(crate) initial_groups: Arc<Vec<Group>>,
    pub order: Vec<Op>,
    pub owners: Vec<Op>,
    pub followers: Vec<Op>,
    // Homes are unique and ordered by room, even for group IDs above 127.
    pub(crate) follower_slots: u128,
    pub(crate) group_followers: Vec<u128>,
    pub(crate) group_returns: Vec<Arrangement>,
    pub(crate) group_anchors: Vec<u128>,
    pub(crate) owner_slots: u128,
    /// Names referenced by an ordinary, single-column owner. Multi-column
    /// owners contribute only their currently active replacement list.
    pub fixed_replacements: OpSet,
    pub variable_replacements: OpSet,
    pub primary_covers: OpSet,
    pub ranked_owners: Vec<Op>,
    pub(crate) ordinary_owners: Vec<Op>,
    pub(crate) full_rest_owners: Vec<Op>,
    pub(crate) exhaust_groups: Vec<Group>,
    pub backup_slots: u128,
    pub fixed_dorm_groups: u128,
    pub groups: Vec<Group>,
    pub(crate) group_mask: Option<u128>,
    workaholic_groups: Vec<bool>,
    pub(crate) has_workaholic_group: bool,
    pub members: Vec<Vec<Op>>,
    pub beds: Vec<Slot>,
    pub group_beds: Vec<Slot>,
    // An automatic bed and a bound group bed can share a physical slot.
    pub(crate) bed_indexes: [u64; SLOTS],
    pub bed_mask: u128,
    pub auto_free: u128,
    pub dorm_order: Vec<(Room, bool)>,
    pub dorm_rank: [[usize; 2]; ROOMS],
    pub run_rooms: Vec<Room>,
    pub excluded: OpSet,
    pub free_exclusions: Vec<Op>,
    pub fia_targets: Vec<Op>,
    pub fia_active: bool,
}

impl Default for Rules {
    fn default() -> Self {
        Self {
            active: 0,
            primary: [NONE; SLOTS],
            sizes: [0; ROOMS],
            runners: [NONE; SLOTS],
            products: [Product::None; ROOMS],
            drone_room: NONE,
            drone_limit: 100,
            free_room: false,
            workers: vec![],
            initial_groups: Arc::default(),
            order: vec![],
            owners: vec![],
            followers: vec![],
            follower_slots: 0,
            group_followers: vec![],
            group_returns: vec![],
            group_anchors: vec![],
            owner_slots: 0,
            fixed_replacements: OpSet::default(),
            variable_replacements: OpSet::default(),
            primary_covers: OpSet::default(),
            ranked_owners: Vec::new(),
            ordinary_owners: Vec::new(),
            full_rest_owners: Vec::new(),
            exhaust_groups: Vec::new(),
            backup_slots: 0,
            fixed_dorm_groups: 0,
            groups: vec![],
            group_mask: None,
            workaholic_groups: vec![],
            has_workaholic_group: false,
            members: vec![],
            beds: vec![],
            group_beds: vec![],
            bed_indexes: [0; SLOTS],
            bed_mask: 0,
            auto_free: 0,
            dorm_order: vec![],
            dorm_rank: [[0; 2]; ROOMS],
            run_rooms: vec![],
            excluded: OpSet::default(),
            free_exclusions: vec![],
            fia_targets: vec![],
            fia_active: false,
        }
    }
}

fn spec(p: &Plan, policy: &Policy, op: Op, home: Slot, seat: Option<&Seat>) -> Spec {
    let lists = &policy.lists;
    let workaholic = lists[6].contains(&op);
    let exhaust = lists[1].contains(&op);
    let rest_full = lists[0].contains(&op);
    let low = lists[2].contains(&op);
    let standby_list = lists[5].contains(&op);
    let blacklisted = workaholic || lists[7].contains(&op);
    let priority = if standby_list
        && home != NONE
        && !dorm(room(home))
        && !workaholic
        && !exhaust
        && !rest_full
    {
        Priority::Standby
    } else if low || home == NONE {
        Priority::Low
    } else {
        Priority::High
    };
    let group = seat.map_or(0, |s| s.bindings[0].group);
    let permanent = workaholic
        || dorm(room(home)) && op != p.fia
        || matches!(room(home), FACTORY | TRAIN) && group == 0;
    let refresh_rooms = policy
        .refresh
        .get(&op)
        .map_or(0, |rs| rs.iter().fold(0, |m, r| m | (1 << r)));
    Spec {
        home,
        workaholic,
        exhaust,
        rest_full,
        low,
        standby_list,
        blacklisted,
        priority,
        group,
        shift_group: 0,
        bindings: seat.map_or_else(|| Arc::from([]), |s| s.bindings.clone()),
        limit: false,
        custom_limit: false,
        workshop: matches!(p.game.name(op), "年" | "司霆惊蛰" | "九色鹿"),
        primary_priority: lists[10].iter().position(|&id| id == op).unwrap_or(NONE),
        preferred: lists[3].contains(&op),
        excluded_free: lists[4].contains(&op),
        refresh_drained: lists[9].contains(&op),
        refresh_trading: lists[8].contains(&op),
        refresh_rooms,
        permanent,
        lower: 0.,
        upper: 24.,
        event_lower: 0.,
        event_upper: 24.,
        event_threshold: 0.,
    }
}

impl Rules {
    pub fn same_group(&self, owner: Op, cover: Op, group: Group) -> bool {
        group != 0
            && owner != cover
            && self
                .workers
                .get(cover)
                .is_some_and(|w| w.high() && w.bound(group))
            && self
                .workers
                .get(owner)
                .is_some_and(|w| w.high() && w.candidates(group).contains(&cover))
    }

    pub fn zero_group(&self, group: Group) -> bool {
        self.workaholic_groups.get(group).copied().unwrap_or(false)
    }
    fn all_workaholic(&self, group: Group) -> bool {
        let mut workers = self.members[group]
            .iter()
            .map(|&id| &self.workers[id])
            .filter(|op| !op.dorm() && (!op.multi() || op.shift_group == group))
            .peekable();
        workers.peek().is_some() && workers.all(|op| op.workaholic)
    }

    pub(super) fn compile(p: &Plan, active: u128, initial: bool) -> Result<Self, String> {
        let game = &p.game;
        let mut policy = p.base.policy.clone();
        let mut seats = [None; SLOTS];
        let mut sizes = p.base.sizes;
        let mut products = p.layout.products;
        for (s, seat) in &p.base.slots {
            seats[*s] = Some(seat)
        }
        for (i, layer) in p.layers.iter().enumerate() {
            if active & (1 << i) == 0 {
                continue;
            }
            for r in 0..ROOMS {
                sizes[r] = sizes[r].max(layer.sizes[r]);
                if layer.products[r] != Product::None {
                    products[r] = layer.products[r];
                }
            }
            for (s, seat) in &layer.slots {
                seats[*s] = Some(seat)
            }
            policy.merge(&layer.policy);
        }
        let mut result = Self {
            active,
            sizes,
            products,
            drone_room: policy
                .drone_room
                .unwrap_or(drone_room(&p.advanced.drone_room)?),
            drone_limit: policy.drone_limit.unwrap_or(p.advanced.drone_count_limit),
            free_room: if initial {
                p.advanced.free_room
            } else {
                policy.free_room.unwrap_or(p.advanced.free_room)
            },
            dorm_order: policy.dorm_order.clone().unwrap_or_default(),
            free_exclusions: policy.lists[4].clone(),
            members: vec![vec![]; p.group_names.len()],
            group_followers: vec![0; p.group_names.len()],
            ..Self::default()
        };
        if result.drone_room != NONE
            && !matches!(
                p.layout.kinds[result.drone_room],
                Kind::Trading | Kind::Manufacture
            )
        {
            return Err("无人机目标不在本次排班中".into());
        }
        let mut home = vec![NONE; game.len()];
        let mut registered = OpSet::default();
        for id in ["但书", "龙舌兰"] {
            if let Some(op) = game.resolve(id) {
                result.excluded.insert(op);
            }
        }
        for (r, &room_name) in ROOM_IDS.iter().enumerate() {
            let mut count = 0;
            for i in 0..sizes[r] {
                let s = slot(r, i);
                let seat =
                    seats[s].ok_or_else(|| format!("副表新增岗位不能使用 Current：{room_name}"))?;
                let id = seat.primary;
                if id == NONE {
                    result.primary[s] = CURRENT;
                    continue;
                }
                count = i + 1;
                result.primary[s] = id;
                if id < game.real_count {
                    if !registered.insert(id) {
                        return Err(format!("重复主班：{}", game.name(id)));
                    }
                    home[id] = s;
                    result.order.push(id);
                    result.owners.push(id);
                    result.owner_slots |= 1 << s;
                    if seat.bindings.len() > 1 {
                        result.followers.push(id);
                        result.follower_slots |= 1 << s;
                        for binding in seat.bindings.iter() {
                            result.group_followers[binding.group] |= 1 << s;
                        }
                    }
                    for binding in seat.bindings.iter() {
                        let g = binding.group;
                        if g > 0 {
                            if result.members[g].is_empty() {
                                result.groups.push(g)
                            }
                            result.members[g].push(id)
                        }
                    }
                    if id == p.fia && game.has(id, "dorm_exchangeAp[000]") {
                        result.fia_targets = seat.bindings[0].candidates.clone();
                        result.fia_active = true;
                    }
                }
                if dorm(r) {
                    let auto = seat.bindings[0].group != 0
                        && seat.bindings.iter().any(|b| b.candidates.contains(&FREE));
                    if auto {
                        result.auto_free |= 1 << s;
                    }
                    if id == FREE || auto {
                        result.bed_mask |= 1 << s;
                        result.beds.push(s);
                    }
                }
                if r >= OUTPUT
                    && let Some(&runner) = seat
                        .bindings
                        .iter()
                        .flat_map(|b| &b.candidates)
                        .find(|&&op| game.is_runner(op))
                {
                    if p.layout.kinds[r] == Kind::Trading {
                        result.runners[s] = runner;
                        result.excluded.insert(runner);
                    }
                    if !p.theoretical && !result.run_rooms.contains(&r) {
                        result.run_rooms.push(r)
                    }
                }
            }
            result.sizes[r] = count;
        }
        for seat in seats.iter().flatten().filter(|s| s.primary != p.fia) {
            for &candidate in seat.bindings.iter().flat_map(|b| &b.candidates) {
                if registered.insert(candidate) {
                    result.order.push(candidate)
                }
            }
        }
        for &id in &policy.lists[4] {
            if registered.insert(id) {
                result.order.push(id)
            }
        }
        for r in DORM..OUTPUT {
            if result.sizes[r] > 0 {
                for i in 0..WIDTH {
                    result.order.push(game.filler(slot(r, i)))
                }
            }
        }
        result.workers = home
            .iter()
            .enumerate()
            .map(|(id, &s)| spec(p, &policy, id, s, seats.get(s).copied().flatten()))
            .collect();
        let mut order = result.dorm_order.clone();
        for &(r, low) in &result.dorm_order {
            if !low && !order.contains(&(r, true)) {
                order.push((r, true))
            }
        }
        for (i, (r, low)) in order.into_iter().enumerate() {
            result.dorm_rank[r][low as usize] = i
        }
        result
            .beds
            .sort_by_key(|&s| (result.dorm_rank[room(s)][0], s % WIDTH));
        result.init_bindings(p)?;
        result.index_returns();
        // A dorm slot can have an ordinary bed and a group bed.
        const { assert!(2 * (OUTPUT - DORM) * WIDTH <= u64::BITS as usize) }
        for (index, &s) in result.beds.iter().chain(&result.group_beds).enumerate() {
            result.bed_indexes[s] |= 1 << index;
        }
        result.init_limits(p, &policy);
        result.initial_groups = Arc::new(result.workers.iter().map(|op| op.group).collect());
        result.group_mask = result
            .groups
            .iter()
            .try_fold(0_u128, |mask, &g| (g < 128).then(|| mask | (1 << g)));
        result.workaholic_groups = (0..result.members.len())
            .map(|g| result.all_workaholic(g))
            .collect();
        result.has_workaholic_group = result.workaholic_groups.contains(&true);
        result.validate(p)?;
        result.index_replacements(p);
        Ok(result)
    }

    fn index_returns(&mut self) {
        self.group_returns
            .resize_with(self.members.len(), Arrangement::default);
        self.group_anchors.resize(self.members.len(), 0);
        for &g in &self.groups {
            for &id in &self.members[g] {
                let spec = &self.workers[id];
                // An independent follower always returns on its own timer.
                // Shared covers are resolved against the live board later.
                if !spec.independent() {
                    self.group_returns[g].set(spec.home, id, self.sizes[room(spec.home)]);
                }
                if spec.anchor() && !spec.multi() {
                    self.group_anchors[g] |= 1 << spec.home;
                }
            }
        }
    }

    fn index_replacements(&mut self, plan: &Plan) {
        self.backup_slots = plan
            .layers
            .iter()
            .fold(0, |mask, l| mask | l.task.addressed());
        for &id in &self.owners {
            let spec = &self.workers[id];
            if spec.rest_full {
                self.full_rest_owners.push(id);
            }
            // A follower whose active group can change has no shift group.
            // Only fixed bindings can require a whole group to exhaust.
            if spec.exhaust
                && spec.group != 0
                && (!spec.multi() || spec.shift_group != 0)
                && !spec.dorm()
                && !self.exhaust_groups.contains(&spec.group)
            {
                self.exhaust_groups.push(spec.group);
            }
            if !spec.dorm()
                && !spec.exhaust
                && !spec.workaholic
                && room(spec.home) != FACTORY
                && (!spec.multi() || spec.shift_group != 0 || spec.independent())
                && (spec.group == 0 || spec.anchor())
            {
                self.ordinary_owners.push(id);
            }
            if spec.dorm() && !spec.multi() && spec.group != 0 {
                self.fixed_dorm_groups |= 1 << spec.home;
            }
            if !spec.dorm() && spec.bindings.iter().any(|b| b.candidates.len() > 1) {
                self.ranked_owners.push(id);
            }
            for binding in spec.bindings.iter() {
                for &candidate in &binding.candidates {
                    if self.workers.get(candidate).is_some_and(Spec::high) {
                        self.primary_covers.insert(candidate);
                    }
                    if id != plan.fia {
                        if spec.multi() {
                            self.variable_replacements.insert(candidate);
                        } else {
                            self.fixed_replacements.insert(candidate);
                        }
                    }
                }
            }
        }
    }

    fn init_bindings(&mut self, p: &Plan) -> Result<(), String> {
        for &id in &self.followers {
            let w = &self.workers[id];
            if w.dorm() {
                continue;
            }
            let mut normal = w.bindings.iter().filter(|b| {
                b.group == 0
                    || !self.members[b.group].iter().any(|&owner| {
                        !self.workers[owner].dorm() && self.same_group(owner, id, b.group)
                    })
            });
            let shift = match (normal.next(), normal.next()) {
                (None, _) if !w.workaholic => {
                    return Err(format!("{}的多绑组至少需要一个正常下班组", p.game.name(id)));
                }
                (Some(b), None) => b.group,
                _ => 0,
            };
            let w = &mut self.workers[id];
            w.shift_group = shift;
            if w.independent() {
                w.group = 0
            } else if shift != 0 {
                w.group = shift
            }
        }
        for &id in &self.owners {
            let w = &self.workers[id];
            if w.dorm()
                && w.group != 0
                && w.bindings.iter().any(|b| {
                    !b.candidates.contains(&FREE)
                        && b.candidates
                            .iter()
                            .any(|&c| self.same_group(id, c, b.group) && !self.workers[c].dorm())
                })
            {
                self.group_beds.push(w.home)
            }
        }
        Ok(())
    }

    fn init_limits(&mut self, p: &Plan, policy: &Policy) {
        let names = |s: &str| p.game.resolve(s).unwrap_or(NONE);
        let ling = names("令");
        let dusk = names("夕");
        let totter = names("铅踝");
        let vermeil = names("红云");
        let (low, high) = if p.ling_mode == 1 {
            (ling, dusk)
        } else {
            (dusk, ling)
        };
        let half = matches!(p.ling_mode, 1 | 2);
        let paired = self.workers.get(vermeil).is_some_and(|w| {
            w.high()
                && self
                    .workers
                    .get(totter)
                    .is_some_and(|t| room(t.home) == room(w.home))
        });
        let mut groups = Vec::new();
        let mut event_groups = Vec::new();
        let mut drained = Vec::new();
        let mut planned = OpSet::default();
        for &id in &self.owners {
            let op = &self.workers[id];
            let g = op.bindings[0].group;
            if op.exhaust && g > 0 {
                drained.push(g);
            }
            if id == ling || id == dusk {
                if g > 0 {
                    event_groups.push(g)
                }
                if op.group > 0 && !op.dorm() {
                    groups.push(op.group)
                }
            }
            planned.insert(id);
            planned.extend(op.candidates(op.group).iter().copied());
        }
        for (id, w) in self.workers.iter_mut().enumerate() {
            if w.high() {
                let g = w.bindings[0].group;
                if half {
                    if id == low {
                        w.event_upper = 12.
                    } else if id == high || event_groups.contains(&g) {
                        w.event_lower = 12.
                    }
                }
                if id == totter {
                    w.event_lower = if paired { 8. } else { 20. };
                    w.event_upper = if paired { 12. } else { 24. };
                }
                let threshold = if w.multi() {
                    p.advanced.resting_threshold
                } else {
                    p.thresholds[g]
                };
                w.event_threshold = if w.exhaust {
                    w.event_lower
                } else if drained.contains(&g) {
                    -1.
                } else {
                    ((w.event_upper - w.event_lower) * threshold + w.event_lower).floor()
                };
            }
            if !planned.contains(id) {
                continue;
            }
            let custom = policy.limits.get(&id);
            w.custom_limit = custom.is_some() || policy.global.is_some();
            w.limit = custom.is_some() || half && id == low;
            let base = policy.global.unwrap_or_else(|| {
                if id == totter && w.high() {
                    if paired {
                        Limits {
                            lower: 8.,
                            upper: 12.,
                        }
                    } else {
                        Limits {
                            lower: 20.,
                            upper: 24.,
                        }
                    }
                } else {
                    Limits {
                        lower: 0.,
                        upper: 24.,
                    }
                }
            });
            let limits = if let Some(&custom) = custom {
                custom
            } else if half && id == low {
                Limits {
                    lower: 0.,
                    upper: 12.,
                }
            } else if half && (id == high || !w.dorm() && groups.contains(&w.group)) {
                Limits {
                    lower: 12.,
                    upper: 24.,
                }
            } else if id == ling || id == dusk || !w.dorm() && groups.contains(&w.group) {
                Limits {
                    lower: 0.,
                    upper: 24.,
                }
            } else {
                base
            };
            w.lower = limits.lower;
            w.upper = limits.upper;
        }
    }

    fn validate(&self, p: &Plan) -> Result<(), String> {
        for &id in &self.owners {
            let w = &self.workers[id];
            if id == p.fia && (w.multi() || w.group != 0) {
                return Err("菲亚梅塔不能参与绑组换班".into());
            }
            if w.dorm() && w.multi() && w.bound(0) {
                return Err("宿舍多绑组不能配置个人空组名列".into());
            }
            for b in w.bindings.iter() {
                if w.multi()
                    && b.candidates.is_empty()
                    && (w.dorm()
                        || !w.workaholic
                        || b.group != 0
                            && self.members[b.group]
                                .iter()
                                .any(|&op| !self.workers[op].workaholic))
                {
                    return Err("多绑组的每一列均需配置替班".into());
                }
                for &c in &b.candidates {
                    if c == FREE {
                        if id == p.fia {
                            return Err("菲亚梅塔不支持 Free 替班".into());
                        }
                        continue;
                    }
                    if self.workers[c].high()
                        && !self.same_group(id, c, b.group)
                        && !(id != c
                            && (w.dorm() && id == p.fia
                                || p.layout.kinds[room(w.home)] == Kind::Trading
                                    && p.game.is_runner(c)))
                    {
                        return Err(format!(
                            "替补干员 {} 必须为同一非空组内的其他主班或未在岗的替班",
                            p.game.name(c)
                        ));
                    }
                }
            }
        }
        for &g in &self.groups {
            // Validation includes every bound worker. Only fixed members
            // participate in the runtime check for returning a resting group.
            let mut workers = self.members[g]
                .iter()
                .map(|&op| &self.workers[op])
                .filter(|op| !op.dorm());
            let needs_anchor =
                workers.clone().next().is_none() || workers.clone().any(|op| !op.workaholic);
            if needs_anchor && !workers.any(|w| w.anchor() && w.group == g) {
                return Err(format!("{} 缺少决定上下班的工作主班", p.name(g)));
            }
        }
        let mut actions = vec![None; p.group_names.len()];
        for req in p.requests(self.active) {
            if actions[req.group].is_some_and(|off| off != req.off) {
                return Err(format!("同组安排了相反的上下班任务：{}", p.name(req.group)));
            }
            actions[req.group] = Some(req.off);
            if !self.members[req.group]
                .iter()
                .any(|&id| self.workers[id].request_group() == req.group)
            {
                return Err(format!("绑组任务找不到工作主班：{}", p.name(req.group)));
            }
        }
        Ok(())
    }
}
