use super::*;
use crate::{
    catalog::GameData,
    plan::Plan,
    scheduler::{urgent, working},
};
use serde_json::{Value, json};
use std::sync::{Arc, LazyLock};

#[test]
fn frozen_queue_only_copies_records_needed_by_departures_or_claims() {
    let empty = Pending::capture([].iter(), [].iter());
    assert!(empty.tasks().is_none());
    let mut queued = [Task::new(T::On, 0), Task::new(T::Release, HOUR)];
    let mut parked = [Task::new(T::Correction, -HOUR)];
    let quiet = Pending::capture(queued.iter(), parked.iter());
    assert!(quiet.tasks().unwrap().is_empty());
    assert!(quiet.queued().is_empty());
    parked[0].retained = true;
    let claimed = Pending::capture(queued.iter(), parked.iter());
    assert_eq!(claimed.queued().len(), 2);
    assert!(
        claimed
            .tasks()
            .unwrap()
            .iter()
            .map(|t| t.id)
            .eq(queued.iter().chain(&parked).map(|t| t.id))
    );
    queued[0].kind = T::Off;
    parked[0].retained = false;
    let departure = Pending::capture(queued.iter(), parked.iter());
    assert_eq!(departure.queued()[0].kind, T::Off);
    assert_eq!(claimed.queued()[0].kind, T::On);
    assert!(claimed.tasks().unwrap()[2].retained);
}

fn data(first: Value, second: Value, beds: Value) -> Data {
    configured(first, second, beds, json!({}))
}

fn configured(first: Value, second: Value, beds: Value, conf: Value) -> Data {
    static GAME: LazyLock<Arc<GameData>> = LazyLock::new(|| Arc::new(GameData::bundled().unwrap()));
    let plan = Plan::compile(
        GAME.clone(),
        json!({"conf":conf,"plan1":{
            "room_3_3":{"name":"发电站","plans":[]},
            "central":{"plans":[first, second]},
            "dormitory_1":{"plans":beds}
        }}),
        json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":true,"weightMode":"custom","inventorySource":"manual"}),
    )
    .unwrap();
    let mut d = Data::new(Arc::new(plan));
    for &id in d.order.clone().iter() {
        if d.spec(id).high() {
            d.set_position(id, d.spec(id).home);
        }
        let sample = d.obs_mut(id);
        sample.stamp = Some(0);
        sample.mood = 24.;
        sample.depletion = 1.;
    }
    d.commit(&Transitions::new());
    d
}

fn basic() -> Data {
    data(
        json!({"agent":"芬","replacement":["香草","翎羽"]}),
        json!({"agent":"克洛丝","replacement":["米格鲁"]}),
        json!([{"agent":"Free"},{"agent":"Free"}]),
    )
}

#[test]
fn compiled_departures_match_active_rosters_through_group_and_plan_changes() {
    use crate::{conditions::Selection, plan::tests::fixture};
    for name in ["21trade-3proviso", "342-smoke-aroma", "shared-working-swap"] {
        let plan = Arc::new(fixture(name).unwrap());
        let mut d = Data::new(plan.clone());
        for mask in std::iter::once(0).chain((0..plan.layers.len()).map(|i| 1u128 << i)) {
            if plan.rules(mask).is_err() {
                continue;
            }
            d.change_rules(Selection {
                plans: mask,
                ..Selection::default()
            })
            .unwrap();
            let owners = d.order.iter().copied().filter(|&id| d.spec(id).high());
            assert!(owners.eq(d.rules.owners.iter().copied()));
            let followers = d.order.iter().copied().filter(|&id| d.spec(id).multi());
            assert!(followers.eq(d.rules.followers.iter().copied()));
            for off in [true, false] {
                d.commit(&d.rules.groups.iter().map(|&g| (g, off)).collect());
                let mut groups = vec![];
                for &id in d.order.iter() {
                    let (s, g) = (d.spec(id), d.group(id));
                    if s.exhaust
                        && g != 0
                        && (!s.multi() || s.shift_group != 0)
                        && !s.dorm()
                        && !groups.contains(&g)
                    {
                        groups.push(g);
                    }
                }
                assert_eq!(groups, exhaust_groups(&d));
                let eligible = |&id: &Op| {
                    let spec = d.spec(id);
                    !spec.dorm()
                        && (d.group(id) == 0 || !spec.standby())
                        && policy::eligible(&d, id, 0., &Options::default(), &groups, false)
                };
                assert!(
                    d.rules.owners.iter().copied().filter(eligible).eq(d
                        .rules
                        .ordinary_owners
                        .iter()
                        .copied()
                        .filter(eligible))
                );
            }
        }
    }
}

#[test]
fn shift_preview_keeps_dependencies_and_discards_only_disposable_returns() {
    let mut d = basic();
    let n = d.rules.primary[0];
    let cover = d.replacements(n)[0];
    let bed = d.beds[0].position;
    d.set_position(n, bed);
    d.set_position(cover, 0);
    d.obs_mut(n).mood = 12.;
    d.beds[0].name = n;
    d.beds[0].time = Some(4 * HOUR);
    let mut pending = vec![Task::new(T::Fia, HOUR)];
    let mut full = pending.clone();
    let expected = resting(&mut d.clone(), &mut full, &Options::default()).unwrap();
    assert!(full.iter().any(|t| t.kind == T::On));
    let (plan, local) = preview_rest(&mut d.clone(), &pending, &Options::default()).unwrap();
    assert_eq!(plan, expected);
    assert!(!local.iter().any(|t| t.kind == T::On));

    pending[0].retained = true;
    let (_, local) = preview_rest(&mut d, &pending, &Options::default()).unwrap();
    assert!(local.iter().any(|t| t.id == pending[0].id));
    assert!(local.iter().any(|t| t.kind == T::On));
}

#[test]
fn ordinary_metadata_reaches_the_same_home_return_after_one_pass() {
    let mut d = basic();
    let n = d.rules.primary[0];
    let cover = d.replacements(n)[0];
    let bed = d.beds[0].position;
    d.set_position(n, bed);
    d.set_position(cover, 0);
    d.obs_mut(n).mood = 12.;
    d.beds[0].name = n;
    d.beds[0].time = Some(4 * HOUR);
    let mut q = vec![Task::new(T::Fia, HOUR), Task::new(T::Empty, HOUR)];
    assert!(metadata::ordinary_fixed_point(&d, &q));
    metadata::plan(&mut d, &mut q).unwrap();
    assert!(metadata::ordinary_fixed_point(&d, &q));
    assert!(q.iter().any(|t| t.kind == T::On && t.plan.get(0) == n));
    let once = q.clone();
    metadata::plan(&mut d, &mut q).unwrap();
    assert_eq!(once.len(), q.len());
    for (first, second) in once.iter().zip(&q) {
        assert_eq!(
            (first.time, first.kind, &first.plan, &first.metadata),
            (second.time, second.kind, &second.plan, &second.metadata)
        );
        if first.kind != T::On {
            assert_eq!(first.id, second.id)
        }
    }
    d.selection.plans = 1;
    assert!(metadata::ordinary_fixed_point(&d, &q));
    q.iter_mut()
        .find(|t| t.kind == T::On)
        .unwrap()
        .plan
        .set(0, cover, 2);
    assert!(!metadata::ordinary_fixed_point(&d, &q));
}

#[test]
fn exceptional_metadata_requires_a_second_pass() {
    let mut d = basic();
    for kind in [T::Fill, T::Off, T::Correction, T::Exhaust, T::Reorder] {
        assert!(!metadata::ordinary_fixed_point(&d, &[Task::new(kind, 0)]));
    }
    let mut task = Task::new(T::On, 0);
    task.retained = true;
    assert!(!metadata::ordinary_fixed_point(
        &d,
        std::slice::from_ref(&task)
    ));
    task.retained = false;
    task.locked = true;
    assert!(!metadata::ordinary_fixed_point(&d, &[task]));
    d.idle = Some(d.now - HOUR);
    assert!(!metadata::ordinary_fixed_point(&d, &[]));
    d.idle = None;
    d.return_times.insert(1, HOUR);
    assert!(!metadata::ordinary_fixed_point(&d, &[]));
}

#[test]
fn empty_bed_check_reports_an_unavailable_ordinary_replacement() {
    let mut d = basic();
    let n = d.rules.primary[0];
    let covers = d.replacements(n).to_vec();
    d.obs_mut(n).mood = 1.;
    d.claims_mut().busy.extend(covers);
    let observed = std::cell::RefCell::new(vec![]);
    let callback = |names: &[Op]| observed.borrow_mut().extend_from_slice(names);
    let mut q = Vec::new();
    dorm::fill_empty(&mut d, &mut q, false, &[], Some(&callback)).unwrap();
    assert!(observed.into_inner().contains(&n));
    assert_eq!(d.at(0), n);
}

fn working_cover() -> (Data, Op, Op, Vec<Task>) {
    let mut d = basic();
    let a = d.rules.primary[0];
    let cover = d.replacements(a)[0];
    let spare = d.replacements(a)[1];
    d.set_position(a, slot(DORM, 0));
    d.set_position(cover, 0);
    d.obs_mut(cover).mood = d.spec(cover).lower;
    let mut queue = vec![];
    assert!(working::sync(&d, &mut queue, &d.products));
    assert_eq!(queue[0].working_check, Some((0, a, cover)));
    (d, cover, spare, queue)
}

#[test]
fn working_failure_requires_changed_evidence() {
    let (mut d, cover, spare, mut queue) = working_cover();
    d.obs_mut(spare).stamp = None;
    let id = queue[0].id;
    working::run(&d, &mut queue, id, &d.products);
    assert!(queue[0].failure.is_some());
    d.now += HOUR;
    d.obs_mut(cover).stamp = Some(HOUR);
    d.obs_mut(spare).stamp = Some(HOUR);
    d.obs_mut(spare).mood = 23.;
    d.obs_mut(spare).prediction = true;
    assert!(!working::sync(&d, &mut queue, &d.products));
    assert!(queue[0].failure.is_some());
    d.obs_mut(spare).prediction = false;
    assert!(working::sync(&d, &mut queue, &d.products));
    assert_eq!((queue[0].id, queue[0].time), (id, 0));
    assert!(queue[0].retained && queue[0].failure.is_none());
    working::run(&d, &mut queue, id, &d.products);
    assert_eq!(queue.len(), 1);
    assert_eq!(queue[0].kind, T::Correction);
    assert_eq!(queue[0].plan.get(0), spare);
    assert_eq!(queue[0].time, HOUR);
}

#[test]
fn future_reservation_blocks_a_cover_until_released() {
    let (d, _, spare, mut queue) = working_cover();
    let mut plan = Arrangement::default();
    plan.set(slot(DORM, 1), spare, d.rules.sizes[DORM]);
    let future = Task::new(T::Correction, 5 * HOUR).with_plan(plan);
    let id = queue[0].id;
    queue.push(future);
    working::run(&d, &mut queue, id, &d.products);
    assert!(queue[0].failure.is_some());
    assert!(!working::sync(&d, &mut queue, &d.products));
    queue.pop();
    assert!(working::sync(&d, &mut queue, &d.products));
    assert_eq!((queue[0].id, queue[0].time), (id, 0));
    working::run(&d, &mut queue, id, &d.products);
    assert_eq!(queue[0].plan.get(0), spare);
}

#[test]
fn retained_rate_check_creates_a_successor_and_tracks_environment() {
    let (mut d, cover, _, mut queue) = working_cover();
    let id = queue[0].id;
    d.obs_mut(cover).mood += 6.;
    d.obs_mut(cover).depletion = 0.;
    working::run(&d, &mut queue, id, &d.products);
    assert!(queue[0].failure.is_some() && queue[0].dependency_wait);
    d.now = HOUR;
    assert!(!working::sync(&d, &mut queue, &d.products));
    d.obs_mut(cover).stamp = Some(HOUR);
    d.obs_mut(cover).depletion = 2.;
    assert!(working::sync(&d, &mut queue, &d.products));
    assert!(!queue[0].dependency_wait);
    working::run(&d, &mut queue, id, &d.products);
    assert_ne!(queue[0].id, id);
    assert_eq!(queue[0].time, 4 * HOUR);
    let neighbor = d.rules.primary[1];
    d.set_position(neighbor, NONE);
    assert!(working::sync(&d, &mut queue, &d.products));
    assert_eq!(queue[0].time, HOUR);
}

#[test]
fn a_binding_change_moves_recovery_between_two_records_of_the_same_bed() {
    let d = data(
        json!({"agent":"芬","group":"a","replacement":["香草"]}),
        json!({"agent":"克洛丝","group":"b","replacement":["米格鲁"]}),
        json!([{"agent":"翎羽","group":"a","replacement":["芬"],
            "group_bindings":[{"group":"b","replacement":["Free"]}]},{"agent":"Free"}]),
    );
    let [a, b] = [d.rules.primary[0], d.rules.primary[1]];
    let [ga, gb] = [d.group(a), d.group(b)];
    let s = slot(DORM, 0);
    let owner = d.at(s);
    let mut edit = Arrangement::default();
    edit.insert(DORM, [a, b]);
    let mut trial = d.project(&[&edit], &Transitions::from([(ga, true)]));
    let bound = trial.bed_index(a).unwrap();
    let other = trial.bed_index(b).unwrap();
    assert!(trial.beds[bound].group);
    trial.beds[bound].time = Some(HOUR);
    trial.beds[other].time = Some(2 * HOUR);
    let same = trial.project(&[&Arrangement::default()], &Transitions::new());
    let switched = same.project(
        &[&Arrangement::default()],
        &Transitions::from([(ga, false), (gb, true)]),
    );
    let free = switched.bed_index(a).unwrap();
    assert_ne!(bound, free);
    assert!(!switched.beds[free].group);
    assert_eq!(switched.at(s), a);
    assert_eq!(switched.group(owner), gb);
    assert_eq!(switched.beds[free].name, a);
    assert_eq!(switched.beds[free].time, None);
    assert_eq!(switched.beds[bound].name, NONE);
    assert_eq!(switched.beds[bound].time, None);
    assert_eq!(switched.beds[other].time, Some(2 * HOUR));
    assert_eq!(same.group(owner), ga);
    assert_eq!(same.beds[bound].time, Some(HOUR));
    assert_eq!(d.at(s), owner);
}

#[test]
fn failed_binding_restores_membership_and_drops_obsolete_recovery() {
    let mut d = data(
        json!({"agent":"芬","group":"a","replacement":["香草"]}),
        json!({"agent":"克洛丝","group":"b","replacement":["米格鲁"]}),
        json!([{"agent":"翎羽","group":"a","replacement":["Free"],
            "group_bindings":[{"group":"b","replacement":["Free"]}]}]),
    );
    let follower = d.rules.primary[slot(DORM, 0)];
    let worker = d.rules.primary[1];
    let target = d.group(worker);
    let previous = d.group(follower);
    assert_ne!(previous, target);
    let shifts = d.shifts.clone();
    d.full_members.insert(target, vec![worker]);
    d.return_times.insert(target, HOUR);
    let first = d.replacements(worker)[0];
    d.claims_mut().excluded.insert(first);
    let mut existing = vec![];
    let mut partial = Arrangement::default();
    let options = Options {
        request_names: Some(&[worker]),
        ..Options::default()
    };
    assert!(!get_resting_plan(
        &mut d,
        &[worker],
        &mut existing,
        &mut partial,
        &options
    ));
    assert!(partial.is_empty() && existing.is_empty());
    assert_eq!(d.group(follower), previous);
    assert_eq!(d.shifts, shifts);
    assert!(!d.full_members.contains_key(&target));
    assert!(!d.return_times.contains_key(&target));
}

#[test]
fn unavailable_beds_do_not_consume_covers_or_change_positions() {
    let mut d = basic();
    let members = [d.rules.primary[0], d.rules.primary[1]];
    let before = d.positions.clone();
    let mut covers = vec![];
    let mut plan = Arrangement::default();
    let limited = Options {
        slots: 1 << slot(DORM, 0),
        ..Options::default()
    };
    assert!(!get_resting_plan(
        &mut d,
        &members,
        &mut covers,
        &mut plan,
        &limited
    ));
    assert!(plan.is_empty() && covers.is_empty());
    assert!(d.beds.iter().all(|b| b.name == NONE));
    let options = Options::default();
    assert!(get_resting_plan(
        &mut d,
        &members,
        &mut covers,
        &mut plan,
        &options
    ));
    assert_eq!(covers.len(), 2);
    assert_eq!(d.positions, before);
    let moves = reorder(&mut d, &plan, &options);
    plan.overlay(&moves, &d.rules.sizes);
    let projected = d.project(&[&plan], &Transitions::new());
    assert_ne!(projected.pos(members[0]), projected.pos(members[1]));
    assert!(members.iter().all(|&id| projected.resting(id)));
}

#[test]
fn urgent_copy_borrows_a_unique_parent_while_locks_remain() {
    let d = basic();
    let a = d.rules.primary[0];
    let b = d.rules.primary[1];
    let spare = d.replacements(a)[1];
    let mut parent = Task::new(T::Off, HOUR);
    parent.urgent_requests = vec![a, b];
    parent.urgent_names = vec![spare];
    parent.urgent_slots = 1 << slot(DORM, 0);
    parent.locked = true;
    parent.lock_names.insert(b);
    parent.lock_slots = 1 << 1;
    let mut copy = Task::new(T::Off, 0);
    copy.urgent_requests = vec![b, a];
    copy.urgent_names = vec![spare];
    copy.urgent_slots = parent.urgent_slots;
    let (names, slots) = coordination::reservations(&d, std::slice::from_ref(&parent), Some(&copy));
    assert!(names.contains(b) && !names.contains(spare));
    assert_eq!(slots, parent.lock_slots);
    let mut other = parent.clone();
    other.id = Task::new(T::Off, 0).id;
    let (names, slots) = coordination::reservations(&d, &[parent, other], Some(&copy));
    assert!(names.contains(b) && names.contains(spare));
    assert_eq!(slots, copy.urgent_slots | (1 << 1));
}

#[test]
fn predicted_full_mood_does_not_release_supporters() {
    let mut d = basic();
    let a = d.rules.primary[0];
    let b = d.rules.primary[1];
    d.set_position(a, slot(DORM, 0));
    let mut owner = Task::new(T::Off, 0);
    owner.urgent_requests = vec![a];
    owner.urgent_support = vec![b];
    urgent::record_recovery(&mut d, &owner, &[]);
    d.obs_mut(a).prediction = true;
    urgent::reconcile(&mut d);
    assert!(urgent::blocked(&d, &[b], &[]));
    d.obs_mut(a).prediction = false;
    urgent::reconcile(&mut d);
    assert!(!urgent::blocked(&d, &[b], &[]));
}

#[test]
fn a_due_exhaustion_keeps_its_only_usable_cover_until_another_one_is_free() {
    let mut d = configured(
        json!({"agent":"芬","replacement":["香草","翎羽"]}),
        json!({"agent":"克洛丝","replacement":["香草"]}),
        json!([{"agent":"Free"},{"agent":"Free"}]),
        json!({"exhaust_require":["芬"]}),
    );
    let a = d.rules.primary[0];
    let [x, y] = [d.replacements(a)[0], d.replacements(a)[1]];
    d.obs_mut(a).mood = 0.;
    d.claims_mut().busy.insert(y);
    let mut t = Task::new(T::Exhaust, 0).meta(d.game().id(a));
    t.dependency_wait = true;
    let reserved = |d: &Data, t: &Task| {
        let mut o = Options::default();
        protect_due_exhaust(d, std::slice::from_ref(t), &mut o);
        o.names.contains(x)
    };
    let beds = d.beds.clone();
    assert!(reserved(&d, &t));
    assert_eq!(d.beds, beds);
    t.time = SECOND;
    assert!(!reserved(&d, &t));
    t.time = 0;
    d.claims_mut().busy.remove(y);
    assert!(!reserved(&d, &t));
}

#[test]
fn only_changed_uncommitted_exhaustion_deadlines_expire() {
    let mut d = basic();
    let a = d.rules.primary[0];
    let b = d.rules.primary[1];
    let due = |id| Task::new(T::Exhaust, HOUR).meta(d.game().id(id));
    let mut retained = due(a);
    retained.retained = true;
    let mut concrete = due(a);
    concrete.plan.set(0, d.replacements(a)[0], 2);
    let mut queue = vec![due(a), due(b), retained, concrete];
    let expected: Vec<_> = queue[1..].iter().map(|t| t.id).collect();
    let old = exhaust::signatures(&d, &queue);
    d.set_position(a, NONE);
    d.obs_mut(a).mood = 0.;
    exhaust::invalidate(&d, &mut queue, &old);
    assert_eq!(queue.len(), 4);
    let changed = data(
        json!({"agent":"芬","replacement":["翎羽","香草"]}),
        json!({"agent":"克洛丝","replacement":["米格鲁"]}),
        json!([{"agent":"Free"},{"agent":"Free"}]),
    );
    exhaust::invalidate(&changed, &mut queue, &old);
    assert_eq!(queue.iter().map(|t| t.id).collect::<Vec<_>>(), expected);
    assert!(queue.iter().all(|t| t.time == HOUR));
}
