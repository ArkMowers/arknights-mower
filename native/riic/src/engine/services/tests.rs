use super::*;
use crate::{catalog::GameData, engine::Detail, plan::Plan, scheduler::task::Failure};
use serde_json::{Value, json};
use std::sync::{Arc, LazyLock};

fn simulation(drone: &str, jaye: bool) -> Simulation {
    static GAME: LazyLock<Arc<GameData>> = LazyLock::new(|| Arc::new(GameData::bundled().unwrap()));
    let mut document: Value = serde_json::from_str(include_str!(
        "../../../../../ui/src/riic/fixtures/income-342-smoke-aroma.json"
    ))
    .unwrap();
    document["backup_plans"] = json!([]);
    document["advanced_settings"]["drone_room"] = drone.into();
    document["advanced_settings"]["drone_interval"] = json!(3);
    if jaye {
        document["plan1"]["room_1_1"]["product"] = "orundum".into();
        document["plan1"]["room_1_1"]["plans"][0]["agent"] = "孑".into();
    }
    let settings = json!({
        "operatorMode":"maximum","warmupDays":0,"sampleDays":1,
        "expectationMode":false,"seed":42,"weightMode":"custom","jayeElite0":jaye
    });
    let plan = Plan::compile(GAME.clone(), document, settings).unwrap();
    let mut s = Simulation::new(Arc::new(plan), Detail::Full).unwrap();
    s.observe_initial();
    s.queue.clear();
    s
}

#[test]
fn notification_uses_strict_gate_and_failure_releases_dispatch() {
    let mut s = simulation("", false);
    let mut t = Task::new(T::Off, MINUTE - 1);
    s.queue.push(t.clone());
    s.notifications().unwrap();
    assert_eq!(s.data.now, 0);
    s.runtime.flags = Default::default();
    s.queue[0].time = MINUTE;
    s.notifications().unwrap();
    assert_eq!(s.data.now, SECOND);
    s.runtime.flags = Default::default();
    t.failure = Some(Arc::new(Failure::default()));
    s.queue[0] = t.clone();
    s.notifications().unwrap();
    assert_eq!(s.data.now, 2 * SECOND);
    assert_eq!((s.queue[0].id, s.queue[0].time), (t.id, t.time));
    assert!(s.queue[0].failure.is_some());
}

#[test]
fn drone_uses_strict_cooldown_and_rechecks_pending_tasks_before_reload() {
    let mut s = simulation("room_1_2", false);
    s.runtime.drone_time = Some(-3 * HOUR);
    s.queue.push(Task::new(T::On, 2 * MINUTE));
    s.todo().unwrap();
    assert_eq!(s.runtime.drone_time, Some(-3 * HOUR));
    assert_eq!(s.runtime.reload_time, Some(0));
    s.runtime.flags = Default::default();
    s.runtime.drone_time = Some(-3 * HOUR - 1);
    s.runtime.reload_time = None;
    s.todo().unwrap();
    assert_eq!(s.runtime.drone_time, Some(3 * SECOND));
    assert_eq!(s.runtime.reload_time, None);
    assert_eq!(s.runtime.detail_room, Some(OUTPUT + 1));
    s.return_to_main().unwrap();
    assert_eq!(s.data.now, 4 * SECOND);
}

#[test]
fn collection_mode_preserves_active_and_retained_tasks() {
    let mut s = simulation("", true);
    assert_eq!(s.runtime.collection, Some(OUTPUT));
    let mut t = Task::new(T::RunOrder, 7).meta(ROOM_IDS[OUTPUT]);
    t.collect_only = true;
    let mut retained = Task::new(T::RunOrder, 8).meta(ROOM_IDS[OUTPUT]);
    retained.collect_only = true;
    retained.retained = true;
    let mut stale = Task::new(T::RunOrder, 9).meta(ROOM_IDS[OUTPUT]);
    stale.collect_only = true;
    s.runtime.active = Some(t.id);
    s.queue.extend([t.clone(), retained.clone(), stale]);
    s.data.set_position(s.plan.jaye, NONE);
    s.sync_collection();
    assert_eq!(s.runtime.collection, None);
    assert!(!s.runtime.run_rooms.contains(&OUTPUT));
    assert_eq!(
        s.queue.iter().map(|t| t.id).collect::<Vec<_>>(),
        [t.id, retained.id]
    );
    s.dispatch_order(&mut t).unwrap();
    assert_eq!(s.queue.len(), 1);
    assert_eq!(s.queue[0].id, retained.id);
    assert_eq!(s.queue[0].time, 8);
    // Only the cached observation was cleared. The live room read finds Jaye
    // again and waits for seven half-second probes before returning.
    assert_eq!(s.runtime.collection, Some(OUTPUT));
    assert_eq!(s.data.now, 7 * SECOND / 2 + ROOM_RETURN);
}

#[test]
fn collection_is_cancelled_after_a_confirmed_departure() {
    let mut s = simulation("", true);
    let mut t = Task::new(T::RunOrder, 0).meta(ROOM_IDS[OUTPUT]);
    t.collect_only = true;
    s.runtime.active = Some(t.id);
    s.queue.push(t.clone());
    s.physical.confirm(&s.data, OUTPUT, &mut []);
    s.dispatch_order(&mut t).unwrap();
    assert_eq!(s.runtime.collection, None);
    assert!(s.queue.is_empty());
    assert_eq!(s.data.now, 0);
}

#[test]
fn failed_collection_refresh_suppresses_duplicate_observations() {
    let mut s = simulation("", true);
    let mut t = Task::new(T::Refresh, 0).meta(ROOM_IDS[OUTPUT]);
    t.failure = Some(Arc::new(Failure::default()));
    s.queue.push(t.clone());
    s.plan_order(OUTPUT).unwrap();
    assert_eq!(s.data.now, 0);
    assert_eq!(s.queue.len(), 1);
    task::consume(&mut s.queue, t.id);
    s.plan_order(OUTPUT).unwrap();
    assert_eq!(s.data.now, ROOM_RETURN);
    assert_eq!(s.queue.len(), 1);
    assert!(s.queue[0].collect_only);
    assert_eq!(s.queue[0].order_due, Some(s.queue[0].time));
}

#[test]
fn expiry_during_io_does_not_complete_unobserved_work() {
    let mut s = simulation("room_1_2", false);
    s.total = hours(2 * SECOND);
    assert!(s.todo().is_err());
    assert_eq!(s.data.now, 2 * SECOND);
    assert_eq!(s.runtime.drone_time, None);
    assert!(!s.runtime.flags.todo);
}
