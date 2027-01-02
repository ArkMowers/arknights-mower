use super::*;
use crate::{
    catalog::GameData,
    engine::Detail,
    plan::{Plan, tests::fixture},
    scheduler::task,
};
use serde_json::json;
use std::sync::LazyLock;

fn simulation() -> Simulation {
    static PLAN: LazyLock<Arc<Plan>> = LazyLock::new(|| {
        Arc::new(Plan::compile(
        Arc::new(GameData::bundled().unwrap()),
        json!({"plan1":{
            "room_3_3":{"name":"发电站","plans":[]},
            "central":{"plans":[{"agent":"芬","group":"A","replacement":["香草","翎羽"]}]},
            "meeting":{"plans":[{"agent":"克洛丝","replacement":["米格鲁"]}]},
            "dormitory_1":{"plans":[{"agent":"Free"}]}
        }}),
        json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":true,"weightMode":"custom","inventorySource":"manual"})
    ).unwrap())
    });
    let mut sim = Simulation::new(PLAN.clone(), Detail::Score).unwrap();
    sim.observe_initial();
    sim.queue.clear();
    sim
}
fn ordinary(sim: &Simulation) -> Task {
    let mut t = Task::new(T::On, -HOUR);
    t.plan.set(0, sim.data.rules.primary[0], 1);
    t
}
fn recover(sim: &mut Simulation, n: Op) {
    let d = &mut sim.data;
    let s = d.beds[0].position;
    d.set_position(n, s);
    let obs = d.obs_mut(n);
    obs.stamp = Some(0);
    obs.mood = 2.;
    obs.prediction = false;
    d.beds[0].name = n;
    d.beds[0].time = Some(HOUR);
    let mut occupants = [n];
    sim.physical.confirm(d, DORM, &mut occupants);
}

#[test]
fn a_later_resource_wait_ignores_the_previous_room_retry() {
    let mut sim = simulation();
    let mut t = ordinary(&sim);
    let primary = t.plan.get(0);
    sim.retain_arrangement(
        &mut t,
        CENTRAL,
        &RoomError::Confirmation("room changed".into()),
    );
    sim.data.obs_mut(primary).stamp = Some(1);
    assert!(sim.resume_failures());
    let mut next = sim.queue[0].clone();
    assert_eq!(next.retry_room, Some(CENTRAL));
    sim.retain(
        &mut next,
        "waiting for cover",
        vec![CENTRAL],
        vec![primary],
        true,
    );
    assert!(!sim.resume_failures());
    sim.data.obs_mut(primary).stamp = Some(2);
    assert!(sim.resume_failures());
    assert_eq!((sim.queue[0].id, sim.queue[0].time), (t.id, t.time));
}

#[test]
fn arrangement_keeps_remaining_work_and_allows_unrelated_dispatch() {
    let mut sim = simulation();
    let mut t = ordinary(&sim);
    let independent = ordinary(&sim);
    assert!(t.equals(&independent));
    sim.queue = vec![t.clone(), independent.clone()];
    let cover = sim.data.replacements(t.plan.get(0))[0];
    t.plan.set(0, cover, 1);
    t.started = true;
    t.locked = true;
    t.lock_names.insert(cover);
    sim.retain_arrangement(
        &mut t,
        CENTRAL,
        &RoomError::Confirmation("room confirmation incomplete".into()),
    );
    task::schedule(&sim.data, &mut sim.queue);
    assert_eq!(task::find(&sim.queue, |_| true).unwrap().id, independent.id);
    task::consume(&mut sim.queue, independent.id);
    sim.data.now += 3 * HOUR;
    sim.data.products[MEETING] = Product::Gold;
    let other = sim.data.rules.primary[slot(MEETING, 0)];
    sim.data.obs_mut(other).stamp = Some(1);
    for _ in 0..3 {
        assert!(!sim.resume_failures());
        assert_eq!(sim.next_run_recovery(), i64::MAX);
        assert!(task::find(&sim.queue, |_| true).is_none());
    }
    sim.prepare_run_entry();
    task::remove_derived(&mut sim.queue);
    assert!(sim.queue.iter().any(|q| q.id == t.id));
    sim.data.obs_mut(cover).stamp = Some(sim.data.now);
    assert!(sim.resume_failures());
    let resumed = sim.queue.iter().find(|q| q.id == t.id).unwrap();
    assert_eq!(resumed.plan, t.plan);
    assert_eq!(resumed.time, -HOUR);
    assert_eq!(resumed.retry_due, Some(-HOUR));
    assert!(
        resumed.started && resumed.locked && resumed.retained && resumed.lock_names.contains(cover)
    );
    assert!(resumed.failure.is_none());
}

#[test]
fn only_new_measurement_position_or_product_reopens_task() {
    for action in 0..3 {
        let mut sim = simulation();
        let mut t = ordinary(&sim);
        let n = t.plan.get(0);
        sim.retain(&mut t, "blocked", vec![], vec![], true);
        sim.data.now = 2 * HOUR;
        sim.data.obs_mut(n).prediction = true;
        sim.data.obs_mut(n).stamp = Some(HOUR);
        sim.data.obs_mut(n).mood = 0.;
        assert!(!sim.resume_failures());
        match action {
            0 => sim.data.obs_mut(n).prediction = false,
            1 => sim.data.set_position(n, NONE),
            _ => sim.data.products[CENTRAL] = Product::Exp,
        }
        assert!(sim.resume_failures());
        assert_eq!(sim.queue[0].time, t.time);
        assert_eq!(sim.queue[0].id, t.id);
        assert!(!sim.resume_failures());
    }
}

#[test]
fn stale_rebuild_preserves_retained_and_future_service_tasks() {
    let mut sim = simulation();
    let mut t = ordinary(&sim);
    sim.retain(&mut t, "blocked", vec![], vec![], false);
    let expired = Task::new(T::Off, 0);
    let protected = Task::new(T::Fia, -HOUR);
    let future = Task::new(T::Depot, HOUR);
    sim.queue
        .extend([expired.clone(), protected.clone(), future.clone()]);
    assert_eq!(sim.next_run_recovery(), 15 * MINUTE + 1);
    sim.data.now = 15 * MINUTE;
    sim.prepare_run_entry();
    assert!(sim.queue.iter().any(|q| q.id == expired.id));
    sim.data.now += 1;
    sim.prepare_run_entry();
    assert!(sim.queue.iter().all(|q| q.id != expired.id));
    for old in [t, protected, future] {
        assert!(
            sim.queue
                .iter()
                .any(|q| q.id == old.id && q.time == old.time)
        );
    }
    assert_eq!(sim.queue.last().unwrap().kind, T::Empty);
}

#[test]
fn refresh_only_rebuilds_an_unstarted_derived_correction() {
    for (derived, started) in [(true, false), (false, false), (true, true)] {
        let mut sim = simulation();
        let mut t = ordinary(&sim);
        t.kind = T::Correction;
        t.derived = derived;
        t.started = started;
        let n = t.plan.get(0);
        let cover = sim.data.replacements(n)[0];
        sim.data.set_position(n, NONE);
        sim.data.set_position(cover, 0);
        sim.retain(&mut t, "correction blocked", vec![], vec![], false);
        assert!(!sim.resume_failures());
        sim.data.set_position(n, 0);
        sim.data.set_position(cover, NONE);
        sim.data.obs_mut(n).stamp = Some(1);
        assert!(sim.resume_failures());
        let q = &sim.queue[0];
        assert_eq!((q.id, q.time), (t.id, t.time));
        if derived && !started {
            assert!(q.plan.is_empty())
        } else {
            assert_eq!(q.plan, t.plan)
        }
    }
}

#[test]
fn same_time_equal_departures_reopen_together_only_on_reservation_release() {
    let mut sim = simulation();
    let t = ordinary(&sim);
    let other = ordinary(&sim);
    let n = t.plan.get(0);
    sim.data.obs_mut(n).mood = 2.;
    let mut projection = sim.data.project(&[], &Default::default());
    projection.set_position(n, NONE);
    let s = projection.beds[0].position;
    let failure = correction::Blocked {
        names: vec![n],
        projection,
        explicit: 1,
        reserved: 1 << s,
    };
    let mut owner = Task::new(T::Off, 0);
    owner.plan.set(s, n, 1);
    let unrelated = Task::new(T::Empty, 0);
    sim.queue = vec![t.clone(), other.clone(), owner.clone(), unrelated.clone()];
    assert!(sim.park_departure(&t, &failure));
    assert!(sim.park_departure(&other, &failure));
    assert_eq!(sim.next_preview_observation(), None);
    assert!(!sim.resume_preview());
    sim.consume_pending(unrelated.id);
    sim.data.now += 2 * HOUR;
    assert!(!sim.resume_preview());
    sim.consume_pending(owner.id);
    assert!(sim.resume_preview());
    assert_eq!(
        sim.queue.iter().map(|q| q.id).collect::<Vec<_>>(),
        [t.id, other.id]
    );
    assert!(sim.queue.iter().all(|q| q.retained && q.time == t.time));
    assert!(sim.data.claims.waiting.is_empty());
}

#[test]
fn exhaust_watches_cover_without_a_room_plan() {
    let mut sim = simulation();
    let n = sim.data.rules.primary[0];
    let spare = sim.data.replacements(n)[1];
    let mut t = Task::new(T::Exhaust, 0).meta(sim.data.game().id(n));
    sim.retain(&mut t, "waiting", vec![], vec![], true);
    sim.data
        .obs_mut(sim.data.rules.primary[slot(MEETING, 0)])
        .stamp = Some(HOUR);
    assert!(!sim.resume_failures());
    sim.data.obs_mut(spare).stamp = Some(HOUR);
    assert!(sim.resume_failures());
}

#[test]
fn parked_owner_keeps_both_reservation_kinds_until_release() {
    for retention in [false, true] {
        let mut sim = simulation();
        let mut t = ordinary(&sim);
        let n = t.plan.get(0);
        let mut owner = Task::new(T::On, -2 * HOUR);
        owner.plan.set(slot(DORM, 0), n, 1);
        owner.retained = true;
        if retention {
            t.retention_wait = Some(vec![n])
        } else {
            owner.urgent_names.push(n);
        }
        sim.queue.push(owner.clone());
        sim.retain(&mut t, "reserved", vec![], vec![], true);
        let mut projection = owner.clone();
        projection.plan = Arrangement::default();
        projection.preview_veto = Some((1, vec![n]));
        assert!(sim.park_preview(&mut projection, &owner, &sim.queue.clone()));
        assert!(sim.data.claims.waiting.contains(n));
        assert_eq!(sim.pending_recovery().len(), 2);
        sim.data.now += HOUR;
        assert!(!sim.resume_failures());
        sim.consume_pending(owner.id);
        assert!(sim.data.claims.waiting.is_empty());
        assert!(sim.resume_failures());
        assert_eq!(sim.queue[0].id, t.id);
    }
}

#[test]
fn backup_veto_observes_only_its_conditions_and_declared_names() {
    let mut sim = simulation();
    let t = ordinary(&sim);
    let n = t.plan.get(0);
    let witness = sim.data.rules.primary[slot(MEETING, 0)];
    let mut preview = t.clone();
    preview.plan = Arrangement::default();
    preview.preview_veto = Some((1, vec![witness]));
    assert!(sim.park_preview(&mut preview, &t, std::slice::from_ref(&t)));
    sim.data.selection.plans = 2;
    sim.data.obs_mut(n).stamp = Some(HOUR);
    sim.data.now = HOUR;
    assert!(!sim.resume_preview());
    assert_eq!(sim.next_preview_observation(), None);
    sim.data.obs_mut(witness).stamp = Some(HOUR);
    assert!(sim.resume_preview());
    assert_eq!(sim.queue[0].id, t.id);
    assert_eq!(sim.queue[0].plan, t.plan);
    assert!(sim.data.claims.waiting.is_empty());
}

#[test]
fn empty_return_requires_fresh_room_evidence_at_the_verified_deadline() {
    let mut sim = simulation();
    let t = ordinary(&sim);
    let n = t.plan.get(0);
    let mut preview = t.clone();
    preview.plan = Arrangement::default();
    assert!(!sim.park_preview(&mut preview, &t, &[]));
    recover(&mut sim, n);
    assert!(sim.park_preview(&mut preview, &t, &[]));
    assert_eq!(sim.next_preview_observation(), Some(HOUR));
    sim.physical.time = 1.;
    sim.sync_clock();
    assert!(!sim.resume_preview());
    assert!(sim.queue.is_empty());
    sim.observe_preview();
    assert_eq!(sim.next_preview_observation(), None);
    assert!(sim.resume_preview());
    assert_eq!(sim.data.obs(n).stamp, Some(HOUR));
    assert_eq!(sim.queue[0].id, t.id);
    assert_eq!(sim.queue[0].time, t.time);
    assert_eq!(sim.queue[0].plan, t.plan);
}

#[test]
fn departure_wait_requires_a_real_occupant_and_timer() {
    let mut sim = simulation();
    let t = ordinary(&sim);
    let n = t.plan.get(0);
    let resident = sim.data.rules.primary[slot(MEETING, 0)];
    recover(&mut sim, resident);
    sim.data.obs_mut(n).mood = 5.;
    let mut projection = sim.data.project(&[], &Default::default());
    projection.set_position(n, NONE);
    let failure = correction::Blocked {
        names: vec![n],
        projection,
        explicit: 1,
        reserved: 0,
    };
    sim.queue.push(t.clone());
    let saved = sim.data.clone();
    for invalid in 0..4 {
        sim.data = saved.clone();
        match invalid {
            0 => sim.data.obs_mut(resident).stamp = None,
            1 => sim.data.obs_mut(resident).prediction = true,
            2 => sim.data.beds[0].time = Some(0),
            _ => sim.data.set_position(resident, NONE),
        }
        assert!(!sim.park_departure(&t, &failure));
        assert_eq!(sim.queue[0].id, t.id);
    }
    sim.data = saved;
    assert!(sim.park_departure(&t, &failure));
    assert_eq!(sim.next_preview_observation(), Some(HOUR));
    assert!(!sim.resume_preview());
    sim.data.obs_mut(resident).stamp = Some(1);
    assert!(sim.resume_preview());
    assert_eq!(sim.queue[0].id, t.id);
    assert_eq!(sim.queue[0].time, t.time);
    assert_eq!(sim.data.pos(n), 0);
}

#[test]
fn large_fixture_exhaust_preserves_identity_through_unchanged_dispatches() {
    for fixture_name in ["21trade-3proviso", "342-smoke-aroma"] {
        let mut sim =
            Simulation::new(Arc::new(fixture(fixture_name).unwrap()), Detail::Score).unwrap();
        sim.observe_initial();
        let n = sim.data.rules.owners[0];
        let mut t = Task::new(T::Exhaust, 0).meta(sim.data.game().id(n));
        sim.queue = vec![t.clone()];
        let rooms = (0..ROOMS)
            .filter(|&r| sim.data.rules.sizes[r] != 0)
            .collect();
        sim.retain(&mut t, "no cover", rooms, vec![], true);
        for elapsed in [SECOND, MINUTE, HOUR] {
            sim.data.now = elapsed;
            assert!(!sim.resume_failures());
        }
        assert!(Arc::ptr_eq(
            t.failure.as_ref().unwrap(),
            sim.queue[0].failure.as_ref().unwrap()
        ));
        sim.data.obs_mut(n).stamp = Some(sim.data.now);
        assert!(sim.resume_failures());
        assert_eq!(sim.queue[0].id, t.id);
        assert_eq!(sim.queue[0].time, t.time);
    }
}
