use super::*;
use crate::{Detail, Engine};
use serde_json::json;

#[test]
fn exhaustion_is_scheduled_from_the_personal_floor() {
    let engine = Engine::load_game_data(&[]).unwrap();
    for (group, full, lead) in [("", "芬", 10), ("g", "克洛丝", 10), ("", "克洛丝", 30)] {
        let plan = engine
            .compile(
                json!({"plan1":{
                    "room_3_3":{"name":"发电站","plans":[]},
                    "central":{"plans":[{"agent":"芬","group":group,"replacement":["香草"]},
                        {"agent":"克洛丝","group":"g","replacement":["米格鲁"]}]},
                    "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"}]}
                },"conf":{"exhaust_require":"芬","rest_in_full":full,
                    "operator_mood_limits":{"芬":{"lower":12,"upper":24}}}}),
                json!({
                    "operatorMode":"maximum","warmupDays":0,"sampleDays":1,
                    "expectationMode":true,"weightMode":"custom","inventorySource":"manual"
                }),
            )
            .unwrap();
        let mut sim = Simulation::new(plan, Detail::Score).unwrap();
        let owner = sim.data.rules.primary[slot(CENTRAL, 0)];
        sim.physical.mood[owner] = 13.;
        sim.observe_initial();
        sim.queue.clear();
        sim.plan_special();
        let time = sim
            .queue
            .iter()
            .find(|t| t.kind == T::Exhaust)
            .unwrap()
            .time;
        let rate = -sim.rate(owner, CENTRAL);
        assert!(rate > 0.);
        assert_eq!(time, us(1. / rate) - lead * MINUTE);
    }
}

#[test]
fn rejected_handoff_does_not_reserve_the_replanned_cover() {
    let plan = Engine::load_game_data(&[]).unwrap()
        .compile(
            json!({"plan1":{
                "room_3_3":{"name":"发电站","plans":[]},
                "central":{"plans":[{"agent":"芬","replacement":["香草","翎羽","米格鲁"]}]},
                "meeting":{"plans":[{"agent":"克洛丝","replacement":["香草"]}]},
                "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"}]}
            },"backup_plans":[{"name":"keep cover","trigger":"op_data.operators['翎羽'].is_working() == True",
                "task":{"central":["香草"]}}]}),
            json!({
                "operatorMode":"maximum","warmupDays":0,"sampleDays":1,
                "expectationMode":true,"weightMode":"custom","inventorySource":"manual"
            }),
        )
        .unwrap();
    let mut sim = Simulation::new(plan, Detail::Score).unwrap();
    let [owner, other, cover, spare, old] =
        ["芬", "克洛丝", "香草", "翎羽", "米格鲁"].map(|n| sim.data.game().lookup(n).unwrap());
    sim.physical.confirm(&sim.data, CENTRAL, &mut [cover]);
    sim.physical.confirm(&sim.data, DORM, &mut [owner]);
    sim.physical.mood[owner] = 8.;
    sim.physical.mood[other] = 8.;
    sim.observe_initial();
    sim.queue.clear();
    let mut support = Task::new(T::Correction, -HOUR);
    support.exhaust_support = true;
    support.coordination = true;
    support.retained = true;
    support.requests.push(other);
    support.plan.set(slot(CENTRAL, 0), old, 1);
    sim.queue.push(support.clone());
    let candidate = sim.with_options(Some(&support), |d, _, o| exhaust::support(d, &[other], o));
    assert_eq!(candidate.unwrap().get(slot(CENTRAL, 0)), spare);
    let error = sim.dispatch(&mut support).unwrap_err();
    sim.reject(&mut support, error).unwrap();
    let held = sim.queue.iter().find(|t| t.id == support.id).unwrap();
    assert!(held.failure.is_some());
    assert_eq!(held.time, -HOUR);
    assert_eq!(held.plan.get(slot(CENTRAL, 0)), old);
}

#[test]
fn failed_room_yields_dispatch_and_resumes_only_after_a_relevant_read() {
    let engine = Engine::load_game_data(&[]).unwrap();
    let plan = engine
        .compile(
            json!({"plan1":{
                "room_3_3":{"name":"发电站","plans":[]},
                "central":{"plans":[{"agent":"芬","replacement":["香草"]}]},
                "meeting":{"plans":[{"agent":"克洛丝","replacement":["米格鲁"]}]},
                "dormitory_1":{"plans":[{"agent":"Free"}]}
            }}),
            json!({
                "operatorMode":"maximum","warmupDays":0,"sampleDays":1,
                "expectationMode":true,"weightMode":"custom","inventorySource":"manual"
            }),
        )
        .unwrap();
    let mut sim = Simulation::new(plan, Detail::Full).unwrap();
    sim.observe_initial();
    sim.runtime.initial_pending = false;
    sim.queue.clear();

    // Both rooms currently have a replacement. Only the central room has
    // exhausted its confirmation retries. Return the other primary first.
    let mut returning = |r| {
        let seat = slot(r, 0);
        let primary = sim.data.rules.primary[seat];
        let cover = sim.data.replacements(primary)[0];
        sim.data.set_position(primary, NONE);
        sim.data.set_position(cover, seat);
        sim.physical.confirm(&sim.data, r, &mut [cover]);
        let mut t = Task::new(T::On, -HOUR);
        t.plan.set(seat, primary, 1);
        t.started = true;
        (t, primary, cover)
    };
    let (mut blocked, central, cover) = returning(CENTRAL);
    let (other, meeting, _) = returning(MEETING);
    sim.queue.extend([blocked.clone(), other.clone()]);
    sim.retain_arrangement(
        &mut blocked,
        CENTRAL,
        &crate::engine::arrange::RoomError::Confirmation("room confirmation incomplete".into()),
    );

    for _ in 0..3 {
        assert!(!sim.resume_failures());
        let selected = sim.ready_task().unwrap().unwrap();
        assert_eq!(selected.id, other.id);
    }
    let mut selected = sim.ready_task().unwrap().unwrap();
    assert!(sim.dispatch(&mut selected).unwrap().is_some());
    assert_eq!(sim.physical.positions[meeting], slot(MEETING, 0));
    assert!(!sim.queue.iter().any(|t| t.id == other.id));
    // An empty dorm also needs its neutral filler. Its dispatch must not
    // retry the central room or depend on the blocked room's reservation.
    let mut fill = sim.ready_task().unwrap().unwrap();
    assert_eq!(fill.kind, T::Fill);
    assert_ne!(fill.id, blocked.id);
    assert!(sim.dispatch(&mut fill).unwrap().is_some());
    let bed = slot(DORM, 0);
    assert_eq!(sim.physical.board.slots[bed], sim.data.game().filler(bed));
    for _ in 0..3 {
        assert!(!sim.resume_failures());
        assert!(sim.ready_task().unwrap().is_none());
        let held = sim.queue.iter().find(|t| t.id == blocked.id).unwrap();
        assert_eq!(held.retry_count, 1);
        assert_eq!(held.time, -HOUR);
        assert_eq!(held.plan, blocked.plan);
        assert!(held.failure.is_some());
        assert_eq!(sim.physical.positions[cover], slot(CENTRAL, 0));
    }

    sim.data.now += SECOND;
    sim.physical.time = hours(sim.data.now);
    assert!(!sim.resume_failures());
    sim.data.obs_mut(cover).stamp = Some(sim.data.now);
    assert!(sim.resume_failures());
    let mut resumed = sim.ready_task().unwrap().unwrap();
    assert_eq!(resumed.id, blocked.id);
    assert_eq!(resumed.time, -HOUR);
    assert_eq!(resumed.retry_due, Some(-HOUR));
    assert_eq!(resumed.plan, blocked.plan);
    assert!(sim.dispatch(&mut resumed).unwrap().is_some());
    assert_eq!(sim.physical.positions[central], slot(CENTRAL, 0));
    assert!(!sim.queue.iter().any(|t| t.id == blocked.id));
}

#[test]
fn deferred_room_does_not_finish_the_dispatch_pass() {
    let plan = Engine::load_game_data(&[]).unwrap().compile(
        json!({"plan1":{
          "room_3_3":{"name":"发电站","plans":[]},
          "central":{"plans":[{"agent":"芬","replacement":["香草"]},{"agent":"克洛丝","replacement":["米格鲁"]}]},
          "meeting":{"plans":[{"agent":"夜刀","replacement":["翎羽"]}]},
          "dormitory_1":{"plans":[{"agent":"Free"}]}
        }}),
        json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":false,
          "fixedSeed":42,"seed":42,"weightMode":"custom","inventorySource":"manual"})
    ).unwrap();
    let mut sim = Simulation::new(plan, Detail::Score).unwrap();
    sim.observe_initial();
    sim.runtime.initial_pending = false;
    let seat = slot(MEETING, 0);
    let original = sim.data.rules.primary[seat];
    let cover = sim.data.replacements(original)[0];
    sim.data.set_position(original, NONE);
    sim.data.set_position(cover, seat);
    sim.physical.confirm(&sim.data, MEETING, &mut [cover]);
    let mut waiting = Task::new(T::Correction, -2 * SECOND);
    waiting.started = true;
    waiting.backup_active = true;
    let first = sim.data.rules.primary[slot(CENTRAL, 0)];
    waiting.plan.insert(CENTRAL, [CURRENT, first]);
    let mut ready = Task::new(T::On, -SECOND);
    ready.plan.set(seat, original, 1);
    ready.started = true;
    sim.queue = vec![waiting.clone(), ready.clone()];
    sim.settle().unwrap();
    // The return releases a cover for the original vacant position.
    // Its selection can resume without inventing another deadline.
    let held = sim.queue.iter().find(|q| q.id == waiting.id).unwrap();
    assert!(held.retained && held.failure.is_none());
    assert_eq!(held.retry_due, Some(waiting.time));
    assert_eq!(held.time, waiting.time);
    assert!(!sim.queue.iter().any(|q| q.id == ready.id));
    assert_eq!(sim.physical.positions[original], seat);
}
