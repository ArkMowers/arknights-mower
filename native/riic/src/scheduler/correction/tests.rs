use super::*;
use crate::{
    catalog::GameData,
    plan::{Plan, tests::fixture},
};
use serde_json::json;
use std::sync::{Arc, LazyLock};

fn smoke() -> Data {
    static PLAN: LazyLock<Arc<Plan>> =
        LazyLock::new(|| Arc::new(fixture("342-smoke-aroma").unwrap()));
    Data::new(PLAN.clone())
}

#[test]
fn correction_preserves_both_occupant_precedences_and_reads_fresh_evidence() {
    let mut d = smoke();
    let n = d.game().resolve("截云").unwrap();
    let cover = d.game().resolve("斯卡蒂").unwrap();
    let s = d.spec(n).home;
    let g = d.group(n);
    d.shifts.insert(g, true);
    d.set_position(cover, s);
    d.obs_mut(n).stamp = Some(0);
    d.obs_mut(n).mood = 8.;
    let last = *d.order.last().unwrap();
    d.set_position(last, s);
    let scan = Scan::new(&d);
    assert_eq!(scan.first[s], cover);
    assert_eq!(scan.first[s], d.at(s));
    assert_eq!(scan.last[s], last);
    assert_eq!(scan.last[s], d.row(room(s))[s % WIDTH]);
    assert!(covered(&d, n) && scan.covered.contains(n));
    assert_eq!(initial(&d, &scan).get(s), n);

    d.claims_mut().excluded.insert(cover);
    assert!(!Scan::new(&d).covered.contains(n));
    d.claims_mut().excluded.remove(cover);
    d.obs_mut(n).mood = d.spec(n).upper;
    assert!(!Scan::new(&d).covered.contains(n));
    d.obs_mut(n).mood = 8.;
    d.shifts.insert(g, false);
    assert!(!Scan::new(&d).covered.contains(n));
}

#[test]
fn correction_checks_current_replacements_for_every_active_binding() {
    let mut d = smoke();
    let groups = d.rules.groups.clone();
    for mask in 0..(1 << groups.len()) {
        let shifts = groups
            .iter()
            .enumerate()
            .map(|(i, &g)| (g, mask & (1 << i) != 0))
            .collect();
        d.commit(&shifts);
        for &n in &d.rules.followers {
            let active = shared::resting_bindings(&d, n, &Transitions::new());
            let replacements = shared::replacements(&d, n, &active);
            for cover in d
                .spec(n)
                .bindings
                .iter()
                .flat_map(|b| b.candidates.iter().copied())
            {
                assert_eq!(
                    departure::replacement(&d, n, cover),
                    replacements.contains(&cover)
                );
            }
        }
        for layer in &d.plan.layers {
            let trial = d.project(&[&layer.task], &Transitions::new());
            let scan = Scan::new(&trial);
            for &n in trial.order.iter() {
                assert_eq!(scan.covered.contains(n), covered(&trial, n));
                assert_eq!(
                    invalid_with(&trial, n, || scan.covered.contains(n)),
                    invalid(&trial, n)
                );
            }
        }
    }
}

#[test]
fn correction_expands_displaced_group_once_in_roster_order() {
    let plan = Plan::compile(
        Arc::new(GameData::bundled().unwrap()),
        json!({"plan1":{
            "central":{"plans":[{"agent":"芬","group":"A","replacement":["香草"]},
                                {"agent":"克洛丝","group":"A","replacement":["米格鲁"]}]},
            "contact":{"plans":[{"agent":"翎羽","group":"A","replacement":["白雪"]}]},
            "dormitory_1":{"plans":[{"agent":"Free"},{"agent":"Free"},{"agent":"Free"}]},
            "room_3_3":{"name":"发电站","plans":[]}
        }}),
        json!({"operatorMode":"maximum","warmupDays":0,"sampleDays":1,"expectationMode":true,"weightMode":"custom","inventorySource":"manual"}),
    )
    .unwrap();
    let mut d = Data::new(Arc::new(plan));
    let names = d.rules.owners.clone();
    for &id in &names {
        d.set_position(d.replacements(id)[0], d.spec(id).home);
    }
    let edit = initial(&d, &Scan::new(&d));
    assert_eq!(
        edit.rows().map(|(r, _)| r).collect::<Vec<_>>(),
        [CENTRAL, CONTACT]
    );
    assert_eq!(edit.names().collect::<Vec<_>>(), names);
    d.claims_mut().waiting.insert(names[0]);
    let edit = initial(&d, &Scan::new(&d));
    assert_eq!(edit.row(CENTRAL), [CURRENT, names[1]]);
    assert_eq!(edit.row(CONTACT), [names[2]]);
}
