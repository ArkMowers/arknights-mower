//! Room precedence and cost-preserving handoff priority. A set of pending
//! rooms fits in one register. The initial order breaks every search tie.
use super::{Simulation, T, Task};
use crate::{
    arrangement::{Arrangement, OpSet},
    model::*,
    scheduler::data::Data,
};
use smallvec::SmallVec;
use std::collections::{HashMap, HashSet};

type Route = SmallVec<[Room; ROOMS]>;
type Mask = u32;
type Edges = [Mask; ROOMS];
fn bit(r: Room) -> Mask {
    1 << r
}
fn mask(rooms: &[Room]) -> Mask {
    rooms.iter().fold(0, |a, &r| a | bit(r))
}
fn right(r: Room) -> bool {
    (MEETING..DORM).contains(&r)
}
fn routable(r: Room) -> bool {
    r != TRAIN && !dorm(r)
}
fn drag(a: Room, b: Room) -> bool {
    if right(a) {
        b >= OUTPUT && !(a == MEETING && (b == OUTPUT + 2 || b == OUTPUT + 8))
    } else {
        a >= OUTPUT && right(b)
    }
}
fn same_entry(a: Room, b: Room) -> bool {
    let side = |r| matches!(r, FACTORY | CONTACT | RECYCLE);
    a == b || (a >= OUTPUT && b >= OUTPUT && a.abs_diff(b) == 6) || side(a) && side(b)
}
fn sorted(work: &[Room], mut pending: Mask, edges: &Edges) -> (Route, usize) {
    let mut path = Route::new();
    while let Some(&r) = work
        .iter()
        .find(|&&r| bit(r) & pending != 0 && edges[r] & pending == 0)
    {
        path.push(r);
        pending ^= bit(r)
    }
    let ready = path.len();
    path.extend(work.iter().copied().filter(|&r| pending & bit(r) != 0));
    (path, ready)
}
struct MapSearch<'a> {
    edges: &'a Edges,
    rooms: &'a [Room],
    end: Option<Room>,
    path: Route,
    failed: HashSet<(Mask, Mask, usize)>,
}
impl MapSearch<'_> {
    fn visit(&mut self, pending: Mask, previous: Room, budget: usize) -> bool {
        if pending == 0 {
            return budget > 0 || self.end.is_none_or(|end| !drag(previous, end));
        }
        // Only three distinct drag patterns are possible for any map.
        let blocked = if previous >= OUTPUT {
            1
        } else if previous == MEETING {
            2
        } else if right(previous) {
            3
        } else {
            0
        };
        let key = (pending, blocked, budget);
        if self.failed.contains(&key) {
            return false;
        }
        for &r in self.rooms {
            if bit(r) & pending == 0 || self.edges[r] & pending != 0 {
                continue;
            }
            let cost = drag(previous, r) as usize;
            if cost > budget {
                continue;
            }
            self.path.push(r);
            if self.visit(pending ^ bit(r), r, budget - cost) {
                return true;
            }
            self.path.pop();
        }
        self.failed.insert(key);
        false
    }
}
fn shorten(rooms: &mut [Room], edges: &Edges, open: bool) {
    let original = rooms.windows(2).filter(|rs| drag(rs[0], rs[1])).count();
    if original == 0 {
        return;
    }
    let after = rooms.len() - usize::from(!open);
    let mut search = MapSearch {
        edges,
        rooms: &rooms[1..after],
        end: rooms.get(after).copied(),
        path: Route::new(),
        failed: HashSet::new(),
    };
    let pending = mask(search.rooms);
    for budget in 0..original {
        if search.visit(pending, rooms[0], budget) {
            let path = search.path;
            rooms[1..after].copy_from_slice(&path);
            return;
        }
    }
}
fn remaining(d: &Data, id: Op, rates: &[f64]) -> Option<f64> {
    let op = d.obs(id);
    let lower = d.spec(id).lower;
    if d.predictive()
        && lower == 0.
        && op.mood == 0.
        && op.stamp.is_some_and(|t| t <= d.now)
        && !op.prediction
        && !d.changed.contains(id)
        && let Some(end) = op.exhaust
    {
        return Some(hours(end - d.now).max(0.));
    }
    let (m, stamp) = d.scheduled_mood(id)?;
    if d.predictive() {
        d.snapshot.as_ref()?;
        if m <= lower {
            return Some(0.);
        }
        let rate = rates[id];
        return rate.is_finite().then(|| {
            if rate > 0. {
                (m - lower) / rate
            } else {
                f64::INFINITY
            }
        });
    }
    if d.changed.contains(id) || op.stamp != Some(stamp) || op.prediction || !d.has_mood(id) {
        return None;
    }
    if lower > 0. && op.mood <= lower {
        return Some(0.);
    }
    if op.mood != 24.
        && let Some(end) = op.exhaust
    {
        return Some(hours(end - d.now).max(0.));
    }
    if m <= lower {
        return Some(0.);
    }
    (op.depletion.is_finite() && op.depletion > 0.)
        .then(|| ((op.mood - lower) / op.depletion - hours(d.now - stamp)).max(0.))
}
fn handoffs(
    sim: &mut Simulation,
    a: &Arrangement,
    ordered: &[Room],
    once: OpSet,
    seen: OpSet,
) -> [Option<f64>; ROOMS] {
    let mut hours = [None; ROOMS];
    let mut work = OpSet::default();
    for (s, n) in a.cells() {
        if !dorm(room(s)) {
            work.insert(n);
        }
    }
    let d = &sim.data;
    let mut occupants = [NONE; SLOTS];
    for &id in d.order.iter() {
        let s = d.pos(id);
        if s != NONE {
            occupants[s] = if occupants[s] == NONE { id } else { CURRENT }
        }
    }
    let mut departing: SmallVec<[(Room, SmallVec<[Op; WIDTH]>); 4]> = SmallVec::new();
    'outer: for &r in ordered {
        if !routable(r) {
            continue;
        }
        let mut workers = SmallVec::new();
        for i in 0..WIDTH {
            let id = occupants[slot(r, i)];
            let target = a.row(r).get(i).copied();
            if id == NONE && target.is_none() {
                continue;
            }
            if id >= CURRENT {
                continue 'outer;
            }
            if target == Some(CURRENT) {
                if seen.contains(id) {
                    continue 'outer;
                }
                continue;
            }
            if target.is_some_and(|n| !once.contains(n)) {
                continue 'outer;
            }
            let spec = d.spec(id);
            let home = room(spec.home);
            if spec.high()
                && !spec.workaholic
                && !work.contains(id)
                && !dorm(home)
                && (home == r || once.contains(id))
            {
                workers.push(id)
            }
        }
        if !workers.is_empty() {
            departing.push((r, workers))
        }
    }
    if departing.len() < 2 {
        return hours;
    }
    let rates = if sim.data.predictive() {
        sim.rates().work.clone()
    } else {
        vec![]
    };
    for (r, workers) in departing {
        let mut min = f64::INFINITY;
        let mut known = true;
        for id in workers {
            if let Some(h) = remaining(&sim.data, id, &rates) {
                min = min.min(h)
            } else {
                known = false
            }
        }
        if known || min == 0. {
            hours[r] = Some(min)
        }
    }
    hours
}

fn extra_out(old: Room, next: Room) -> i32 {
    i32::from(old != next && (0..ROOMS).any(|r| routable(r) && drag(next, r) && !drag(old, r)))
}
fn extra_in(old: Room, next: Room) -> i32 {
    i32::from(old != next && (0..ROOMS).any(|r| routable(r) && drag(r, next) && !drag(r, old)))
}
struct Handoff<'a> {
    initial: &'a [Room],
    work: &'a [Room],
    edges: &'a Edges,
    choices: [Mask; ROOMS],
    priority: Route,
    returns: HashMap<Mask, i32>,
    failed: HashSet<(Room, i32, Mask)>,
    path: Route,
}
impl Handoff<'_> {
    fn resumed(&self, pending: Mask) -> Route {
        let mut result = sorted(self.work, pending, self.edges).0;
        result.extend_from_slice(&self.initial[self.work.len()..]);
        result
    }
    fn return_cost(&mut self, pending: Mask) -> i32 {
        let index = self.initial.len() - pending.count_ones() as usize;
        let old = mask(&self.initial[index..]);
        if old == pending {
            return 0;
        }
        if let Some(&cost) = self.returns.get(&pending) {
            return cost;
        }
        let old = self.resumed(old);
        let next = self.resumed(pending);
        let mut extra = extra_in(old[0], next[0]);
        for (a, b) in old.windows(2).zip(next.windows(2)) {
            let direct = i32::from(drag(b[0], b[1])) - i32::from(drag(a[0], a[1]));
            extra += direct.max(extra_out(a[0], b[0]) + extra_in(a[1], b[1]));
        }
        self.returns.insert(pending, extra);
        extra
    }
    fn visit(&mut self, pending: Mask, previous: Room, extra: i32) -> bool {
        if pending == 0 {
            return extra <= 0;
        }
        let key = (previous, extra, pending);
        if self.failed.contains(&key) {
            return false;
        }
        let index = self.path.len();
        let old = self.initial[index];
        let choices = self.choices[index];
        for i in 0..self.priority.len() {
            let r = self.priority[i];
            if pending & choices & bit(r) == 0
                || choices.count_ones() > 1 && pending & self.edges[r] != 0
            {
                continue;
            }
            if index == 0 && !same_entry(old, r) {
                continue;
            }
            let direct = if index == 0 {
                extra
            } else {
                extra + i32::from(drag(previous, r)) - i32::from(drag(self.initial[index - 1], old))
            };
            let rest = pending ^ bit(r);
            if rest != 0
                && index < self.work.len()
                && direct + extra_out(old, r) + self.return_cost(rest) > 0
            {
                continue;
            }
            self.path.push(r);
            if self.visit(rest, r, direct) {
                return true;
            }
            self.path.pop();
        }
        self.failed.insert(key);
        false
    }
}
fn prioritize(route: Route, work: &[Room], edges: &Edges, times: &[Option<f64>; ROOMS]) -> Route {
    let mut choices = [0; ROOMS];
    let mut priority = route.clone();
    let mut i = 0;
    while i < route.len() {
        let mut j = i + 1;
        if times[route[i]].is_some() {
            while j < route.len() && times[route[j]].is_some() {
                j += 1
            }
        }
        choices[i..j].fill(mask(&route[i..j]));
        priority[i..j].sort_by(|&a, &b| {
            times[a]
                .partial_cmp(&times[b])
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        i = j;
    }
    if route == priority {
        return route;
    }
    let mut search = Handoff {
        initial: &route,
        work,
        edges,
        choices,
        priority,
        returns: HashMap::new(),
        failed: HashSet::new(),
        path: Route::new(),
    };
    if search.visit(mask(&route), NONE, 0) {
        search.path
    } else {
        route
    }
}
pub(super) fn order(sim: &mut Simulation, t: &Task) -> Route {
    let a = &t.plan;
    let work: Route = a
        .rows()
        .filter_map(|(r, _)| (!dorm(r)).then_some(r))
        .collect();
    let mut edges = [0; ROOMS];
    let mut pending = mask(&work);
    for &r in &work {
        for &n in a.row(r) {
            if !sim.data.has(n) {
                continue;
            }
            let from = room(sim.data.pos(n));
            if from != r && from != NONE {
                edges[r] |= bit(from) & pending
            }
        }
    }
    let (mut path, ready) = sorted(&work, pending, &edges);
    path.extend((DORM..OUTPUT).filter(|&r| a.has(r)));
    if ready < 2
        || t.started
        || !matches!(t.kind, T::On | T::Off | T::Correction | T::Empty)
        || t.retains()
        || t.strict
        || t.retry_room.is_some()
        || !t.recovery_restore.is_empty()
        || t.locked
        || t.exhaust_support
    {
        return path;
    }
    let mut seen = OpSet::default();
    let mut once = OpSet::default();
    for id in a.names() {
        if seen.insert(id) {
            once.insert(id);
        } else {
            once.remove(id)
        }
    }
    let ordered = path.clone();
    pending = 0;
    for &r in &ordered[..ready] {
        if routable(r) && !a.row(r).is_empty() && a.row(r).iter().all(|&id| once.contains(id)) {
            pending |= bit(r)
        }
    }
    let open =
        sim.runtime.run_rooms.is_empty() && pending == mask(&path) && pending & bit(CENTRAL) == 0;
    let mut start = 0;
    for end in 1..path.len() {
        if end == path.len() - 1 || pending & bit(path[end]) == 0 {
            if end - start >= if open { 2 } else { 3 } {
                shorten(&mut path[start..=end], &edges, open)
            }
            start = end;
        }
    }
    if t.kind == T::Off && t.coordination {
        let mut times = handoffs(sim, a, &ordered[..ready], once, seen);
        if !open {
            times[*path.last().unwrap()] = None
        }
        prioritize(path, &work, &edges, &times)
    } else {
        path
    }
}
