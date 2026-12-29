use super::*;
use crate::{
    catalog::GameData,
    plan::{Plan, tests::fixture},
};
use serde_json::json;
use std::sync::Arc;

#[test]
fn requested_rest_matches_ordered_binding_intersections() {
    let mut d = Data::new(Arc::new(fixture("shared-working-swap").unwrap()));
    let owner = d.game().lookup("乌尔比安").unwrap();
    let groups: Vec<_> = d.spec(owner).bindings.iter().map(|b| b.group).collect();
    assert_eq!(groups.len(), 3);
    for resting in 0..8 {
        for (i, &g) in groups.iter().enumerate() {
            d.shifts.insert(g, resting & (1 << i) != 0);
        }
        for requested in 0..8 {
            let names: Vec<_> = d
                .order
                .iter()
                .rev()
                .copied()
                .filter(|&n| {
                    groups
                        .iter()
                        .enumerate()
                        .any(|(i, &g)| g == d.group(n) && requested & (1 << i) != 0)
                })
                .collect();
            let changes: Transitions = d
                .request_groups(&names)
                .into_iter()
                .map(|g| (g, true))
                .collect();
            let active = shared::resting_bindings(&d, owner, &changes);
            assert_eq!(
                covers(&d, owner, &names),
                shared::replacements(&d, owner, &active)
            );
            for &id in d.order.iter() {
                assert_eq!(
                    primary_replacement(&d, owner, id, &names),
                    active
                        .iter()
                        .any(|&g| shared::same_primary(&d, owner, id, Some(g)))
                );
            }
        }
    }
}

#[test]
fn handoff_displaces_a_busy_cover_to_the_first_eligible_spare() {
    let plan = Plan::compile(
        Arc::new(GameData::bundled().unwrap()),
        json!({"plan1":{
            "room_3_3":{"name":"发电站","plans":[]},
            "central":{"plans":[
                {"agent":"芬","replacement":["香草"]},
                {"agent":"克洛丝","replacement":["香草","翎羽","米格鲁"]}
            ]},
            "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"}]}
        }}),
        json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":true,"weightMode":"custom","inventorySource":"manual"}),
    )
    .unwrap();
    let mut d = Data::new(Arc::new(plan));
    let owner = d.rules.primary[0];
    let [cover, first, second] =
        ["香草", "翎羽", "米格鲁"].map(|name| d.game().lookup(name).unwrap());
    d.set_position(owner, 0);
    d.set_position(cover, 1);
    for id in [cover, first, second] {
        d.obs_mut(id).stamp = Some(0);
        d.obs_mut(id).mood = 24.;
    }
    let options = Options::default();
    assert_eq!(handoff(&d, &[owner], &options).unwrap().get(1), first);
    d.claims_mut().busy.insert(first);
    assert_eq!(handoff(&d, &[owner], &options).unwrap().get(1), second);
    d.claims_mut().busy.insert(second);
    assert!(handoff(&d, &[owner], &options).is_none());
    assert_eq!(d.at(1), cover);
}

fn recall_fixture(calculated: bool, full: &str, group: &str) -> (Data, [Op; 3]) {
    let plan = Plan::compile(
        Arc::new(GameData::bundled().unwrap()),
        json!({"plan1":{
            "room_3_3":{"name":"发电站","plans":[]},
            "room_3_2":{"name":"发电站","plans":[]},
            "room_1_1":{"name":"制造站","plans":[{"agent":"芬","group":group,"replacement":["香草"]}]},
            "room_1_2":{"name":"制造站","plans":[{"agent":"克洛丝","group":group,"replacement":[if group.is_empty() { "香草" } else { "米格鲁" }]}]},
            "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"},{"agent":"Free"}]}
        },"conf":{"rest_in_full":full,"operator_mood_limits":{"芬":{"lower":0,"upper":24}}},
        "advanced_settings":{"test_mood_calculation":calculated}}),
        json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":true,"weightMode":"custom","inventorySource":"manual"}),
    ).unwrap();
    let mut d = Data::new(Arc::new(plan));
    let [a, b, x] = ["芬", "克洛丝", "香草"].map(|n| d.game().lookup(n).unwrap());
    assert!(d.spec(a).limit);
    let (ha, hb) = (d.spec(a).home, d.spec(b).home);
    d.set_position(a, d.beds[0].position);
    d.beds[0].name = a;
    d.beds[0].time = Some(4 * HOUR);
    d.set_position(b, hb);
    d.set_position(x, ha);
    for (id, mood) in [(a, 24.), (b, 0.), (x, 24.)] {
        d.obs_mut(id).stamp = Some(0);
        d.obs_mut(id).mood = mood;
    }
    (d, [a, b, x])
}

#[test]
fn personal_cap_precedes_ordinary_and_urgent_recall() {
    let (mut d, [a, b, _]) = recall_fixture(true, "", "");
    let ha = d.spec(a).home;
    let mut proposal = Arrangement::default();
    proposal.set(ha, a, 1);
    for mood in [24., 20., 21.4, 23.999] {
        d.obs_mut(a).mood = mood;
        for urgent in [false, true] {
            let options = Options {
                urgent,
                ..Default::default()
            };
            assert_eq!(
                super::super::exhaust::validate(&d, &proposal, &[b], &options),
                mood == 24.,
                "final check at {mood}, urgent={urgent}"
            );
            assert_eq!(
                super::super::exhaust::support(&d, &[b], &options).is_some(),
                mood == 24.,
                "candidate search at {mood}, urgent={urgent}"
            );
        }
    }
}

#[test]
fn calculated_recall_uses_current_mood_in_every_position() {
    let (mut d, [a, b, _]) = recall_fixture(true, "", "");
    d.set_position(b, NONE);
    for pos in [d.beds[0].position, NONE, d.spec(b).home] {
        d.set_position(a, pos);
        for (stamp, value, allowed) in [
            (0, 20., false),
            (0, 24., true),
            (-1, 24., false),
            (0, f64::NAN, false),
            (0, 25., false),
        ] {
            d.snapshot = Some((stamp, Arc::new(vec![value; a + 1])));
            assert_eq!(recall_ready(&d, a), allowed);
        }
    }
    let (mut d, [a, b, _]) = recall_fixture(false, "", "");
    d.obs_mut(a).mood = 20.;
    assert!(recall_ready(&d, a));
    d.set_position(a, NONE);
    assert!(recall_ready(&d, a));
    d.set_position(b, NONE);
    d.set_position(a, d.spec(b).home);
    assert!(!recall_ready(&d, a));
}

#[test]
fn scheduled_return_allowance_does_not_waive_calculated_full_recall() {
    for calculated in [true, false] {
        let (mut d, [a, b, _]) = recall_fixture(calculated, "芬", "G");
        d.obs_mut(a).mood = 23.99;
        assert!(d.spec(a).rest_full && d.working(b));
        for seconds in [89, 90, 91] {
            d.beds[0].time = Some(seconds * SECOND);
            assert_eq!(crate::scheduler::recovery::ready(&d, a), seconds <= 90);
            assert_eq!(recall_ready(&d, a), !calculated && seconds <= 90);
            assert_eq!(recall_ready(&d, b), !calculated && seconds <= 90);
        }
        d.set_position(b, NONE);
        assert!(!recall_ready(&d, b));
        d.obs_mut(a).mood = 24.;
        assert!(recall_ready(&d, a) && recall_ready(&d, b));
    }
}
