use super::*;
use crate::{catalog::GameData, plan::Plan};
use serde_json::json;
use std::sync::{Arc, LazyLock};

fn data() -> Data {
    static PLAN: LazyLock<Arc<Plan>> = LazyLock::new(|| {
        Arc::new(Plan::compile(
        Arc::new(GameData::bundled().unwrap()),
        json!({"plan1":{
            "room_3_3":{"name":"发电站","plans":[]},
            "central":{"plans":[{"agent":"芬","replacement":["香草"]},
                                  {"agent":"克洛丝","replacement":["米格鲁"]}]},
            "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"}]}
        },"advanced_settings":{"free_room":true}}),
        json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":true,"weightMode":"custom","inventorySource":"manual"}),
    ).unwrap())
    });
    Data::new(PLAN.clone())
}

fn edit(s: Slot, id: Op) -> Arrangement {
    let mut plan = Arrangement::default();
    plan.set(s, id, 2);
    plan
}

#[test]
fn later_pending_conflict_by_name_or_slot_sets_the_return_floor() {
    let d = data();
    let [a, b] = [d.rules.primary[0], d.rules.primary[1]];
    let pending = [
        Pending::new(&Task::new(T::Correction, HOUR).with_plan(edit(0, FREE))),
        Pending::new(&Task::new(T::Reorder, 2 * HOUR).with_plan(edit(1, a))),
        Pending::new(&Task::new(T::Correction, 3 * HOUR).with_plan(edit(1, b))),
    ];
    assert_eq!(
        generate::after_pending(&edit(0, a), &pending),
        2 * HOUR + SECOND
    );
    assert_eq!(
        generate::after_pending(&edit(1, FREE), &pending),
        3 * HOUR + SECOND
    );
    assert_eq!(
        generate::after_pending(&edit(0, FREE), &pending),
        HOUR + SECOND
    );
    assert_eq!(
        generate::after_pending(&edit(slot(DORM, 0), FREE), &pending),
        i64::MIN
    );
}

#[test]
fn projected_bed_consumption_keeps_physical_release_fallback_and_ties() {
    let mut d = data();
    let [a, b] = [d.rules.primary[0], d.rules.primary[1]].map(|id| d.replacements(id)[0]);
    for (i, name) in [a, b].into_iter().enumerate() {
        d.set_position(name, d.beds[i].position);
        d.beds[i].name = name;
        d.beds[i].time = Some(HOUR);
    }
    let beds = d.beds.clone();
    let tasks = generate::generate(
        &d,
        smallvec::smallvec![
            Batch {
                kind: Kind::Ordinary,
                names: smallvec::smallvec![a],
                due: HOUR
            },
            Batch {
                kind: Kind::Release,
                names: smallvec::smallvec![a, b],
                due: HOUR
            },
        ],
        &[],
        &[],
        Vec::new(),
    );
    assert_eq!(tasks.len(), 3);
    assert_eq!((tasks[0].kind, tasks[0].time), (T::On, HOUR - 8 * MINUTE));
    for (i, name) in [a, b].into_iter().enumerate() {
        let task = &tasks[i + 1];
        assert_eq!((task.kind, task.time), (T::Release, HOUR));
        assert_eq!(task.metadata, d.game().id(name));
        assert_eq!(task.plan.get(beds[i].position), FREE);
    }
    assert_eq!(beds, d.beds);
}

#[test]
fn an_on_time_return_does_not_delay_an_unrelated_group_with_the_same_timer() {
    let d = data();
    let [a, b] = [d.rules.primary[0], d.rules.primary[1]];
    let batch = |kind, n| Batch {
        kind,
        due: HOUR,
        names: smallvec::smallvec![n],
    };
    let tasks = generate::generate(
        &d,
        smallvec::smallvec![batch(Kind::OnTime, a), batch(Kind::Ordinary, b)],
        &[],
        &[],
        vec![],
    );
    assert_eq!(tasks.len(), 2);
    assert_eq!(
        (tasks[0].plan.get(1), tasks[0].time),
        (b, HOUR - 8 * MINUTE)
    );
    assert_eq!((tasks[1].plan.get(0), tasks[1].time), (a, HOUR));
}

#[test]
fn previous_backup_target_yields_to_another_returning_primary() {
    let d = data();
    let [a, b] = [d.rules.primary[0], d.rules.primary[1]];
    let mut prior = [Position::default(); OpSet::LIMIT];
    prior[a] = Position::new(1);
    let run = |names| {
        generate::generate(
            &d,
            smallvec::smallvec![Batch {
                kind: Kind::Full,
                names,
                due: HOUR
            }],
            &prior,
            &[],
            Vec::new(),
        )
    };
    let alone = run(smallvec::smallvec![a]);
    assert_eq!(alone[0].plan.get(1), a);
    let together = run(smallvec::smallvec![a, b]);
    assert_eq!(together[0].plan.row(CENTRAL), [a, b]);
}

#[test]
fn rebuilding_disposable_tasks_reuses_the_queue_and_keeps_the_return_time() {
    let mut d = data();
    let name = d.rules.primary[0];
    let cover = d.replacements(name)[0];
    d.set_position(cover, 0);
    d.set_position(d.rules.primary[1], 1);
    d.set_position(name, d.beds[0].position);
    d.obs_mut(name).stamp = Some(0);
    d.obs_mut(name).mood = 12.;
    d.beds[0].name = name;
    d.beds[0].time = Some(HOUR);
    let mut q = Vec::with_capacity(8);
    q.push(Task::new(T::On, 0).with_plan(edit(0, name)));
    let storage = q.as_ptr();
    for _ in 0..2 {
        plan(&mut d, &mut q).unwrap();
        let next = q.iter().find(|t| t.kind == T::On).unwrap();
        assert_eq!((next.time, next.plan.get(0)), (HOUR - 8 * MINUTE, name));
        assert_eq!(q.as_ptr(), storage);
        assert_eq!(d.beds[0].name, name);
    }
}
