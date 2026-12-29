use super::*;
use crate::plan::tests::fixture;
use serde_json::json;

#[test]
fn interval_numbers() {
    assert_eq!(number(-0.), "0");
    assert_eq!(number(42.), "42");
    assert_eq!(number(1.23e-6), "0.00000123");
    assert_eq!(number(-1.23e-6), "-0.00000123");
    assert_eq!(number(1.23e-7), "1.23e-7");
    assert_eq!(number(0.0000123), "0.0000123");
}

fn sample() -> Value {
    json!({
      "success":true,
      "simulationReport":{
        "assumptions":{"warmupHours":2},
        "observedHours":4,"elapsedHours":6,
        "production":{"sampleDrones":{"opening":3,"closing":8}},
        "operators":[],
        "compactSegments":{
            "operators":["a","b"],
            "times":[1,3,3,4,4,5,5,6],
            "positions":[
              [{"room_1_1_0":"a"},{}],
              [{"room_1_1_1":"a","dormitory_1_0":"b"},{}],
              [{"dormitory_1_0":"b"},{"dormitory_1_1":"a"}]
            ],
            "indexes":[0,1,1,2],
            "widths":[1,2,2,2],
            "moods":[6,3,12,0,15,0,17],
            "rooms":["room_1_1"],
            "efficiency":[110,130,120,100]
        }
      }
    })
}

#[test]
fn worker_moves_in_place_before_exhaustion_then_rests() {
    let plan = fixture("21trade-3proviso").unwrap();
    let mut result = sample();
    let before = result["simulationReport"].clone();
    enrich(&mut result, &plan).unwrap();
    assert_eq!(result["simulationReport"], before);
    let timeline = &result["timelineData"];
    let a = rows(&timeline["operatorTracks"][0], "intervals");
    assert_eq!(a.len(), 3);
    assert_eq!(a[0]["duration"], 2.);
    assert_eq!(a[0]["slotKey"], "room_1_1_0");
    assert_eq!(a[0]["startMorale"], 6.);
    assert_eq!(a[0]["endMorale"], 3.);
    assert_eq!(a[0]["efficiencyPercent"], 110.);
    assert_eq!(a[1]["status"], "exhausted");
    assert_eq!(a[2]["status"], "resting");
    assert_eq!(a[2]["isDormitory"], true);
    let b = rows(&timeline["operatorTracks"][1], "intervals");
    assert_eq!(b[0]["status"], "idle");
    assert!(b[0].get("startMorale").is_none());
    assert_eq!(b[1]["status"], "resting");
    assert_eq!(b[1]["isDormitory"], false);
    let facility = rows(timeline, "facilityTracks")
        .iter()
        .find(|f| f["roomId"] == "room_1_1")
        .unwrap();
    assert_eq!(facility["slots"][0]["intervals"][0]["duration"], 1.);
    assert_eq!(facility["slots"][1]["intervals"][1]["status"], "working");
    let stability = &result["stability"];
    assert_eq!(stability["roomComparisons"][0]["firstEfficiency"], 120.);
    assert_eq!(stability["roomComparisons"][0]["secondEfficiency"], 110.);
    assert_eq!(stability["maxWorkFractionDifference"], 0.5);
    assert_eq!(stability["drones"]["change"], 5.);
}

#[test]
fn truncated_mood_column_never_publishes_partial_views() {
    let plan = fixture("21trade-3proviso").unwrap();
    let mut result = sample();
    result["simulationReport"]["compactSegments"]["moods"]
        .as_array_mut()
        .unwrap()
        .pop();
    let before = result.clone();
    assert!(enrich(&mut result, &plan).is_err());
    assert_eq!(result, before);
}

#[test]
fn tied_events_keep_source_order_and_logs_preserve_total() {
    let plan = fixture("21trade-3proviso").unwrap();
    let mut report = json!({
        "events":[{"type":"shift-on","time":1},{"type":"shift-off","time":2}],
        "production":{"events":[
          {"type":"trade-drone","roomId":"room_1_1","time":2,"amount":1.125},
          {"type":"trade-drone","roomId":"room_1_1","time":2,"amount":1},
          {"type":"drone","roomId":"room_2_1","time":2,"amount":0}
        ]}
    });
    let (log, rooms) = events::log(&report, &plan.game, 2., None);
    assert_eq!(rooms, json!(["room_1_1"]));
    assert_eq!(log["total"], 3);
    assert_eq!(log["entries"][0]["type"], "下班休息");
    assert_eq!(log["entries"][1]["detail"], "数量 1.13");
    report["events"] = Value::Array(vec![json!({"type":"other","time":2}); 5001]);
    let (log, _) = events::log(&report, &plan.game, 2., None);
    assert_eq!(log["total"], 5003);
    assert_eq!(rows(&log, "entries").len(), 5000);
}

#[test]
fn streaming_matches_materialized_tracks_and_preserves_omitted_fields() {
    use serde::Deserialize;
    let plan = fixture("21trade-3proviso").unwrap();
    let mut result = sample();
    let report = &mut result["simulationReport"];
    report["events"] = json!([{"time":3,"type":"shift-off","operators":["a"]}]);
    report["operators"] = json!([
        {"operatorId":"a","operatorName":"别名","workFraction":0.75},
        {"operatorId":"b","workFraction":0.25}
    ]);
    let mut expected = result.clone();
    enrich(&mut expected, &plan).unwrap();
    let columns = Columns::deserialize(&result["simulationReport"]["compactSegments"]).unwrap();
    let timeline = build_recorded(&mut result, &plan, &columns, &ProductionLog::default()).unwrap();
    assert_eq!(result.get("timelineData"), Some(&Value::Null));
    let encoded = serde_json::to_vec(&timeline).unwrap();
    let decoded: Value = serde_json::from_slice(&encoded).unwrap();
    let direct = timeline.into_value();
    assert_eq!(encoded, serde_json::to_vec(&direct).unwrap());
    assert_eq!(decoded, direct);
    assert_eq!(direct["events"][0]["type"], "shift-off");
    assert_eq!(direct["events"][0]["operatorIds"], json!(["a"]));
    let worker = &direct["operatorTracks"][0];
    assert_eq!(worker["operatorName"], "别名");
    assert_eq!(worker["intervals"][0]["operatorName"], "别名");
    assert_eq!(worker["intervals"][0]["id"], "op_a_0");
    let idle = &direct["operatorTracks"][1]["intervals"][0];
    assert_eq!(idle["roomType"], "");
    assert!(idle.get("startMorale").is_none());
    let f = rows(&direct, "facilityTracks")
        .iter()
        .find(|f| f["roomId"] == "room_1_1")
        .unwrap();
    let span = &f["slots"][0]["intervals"][0];
    assert_eq!(span["id"], "room_1_1_0_0");
    assert_eq!(span["operatorName"], "a");
    result["timelineData"] = direct;
    assert_eq!(result, expected);
}

#[test]
fn uninterrupted_placement_preserves_endpoints_and_all_stability_samples() {
    let plan = fixture("21trade-3proviso").unwrap();
    let mut result = sample();
    let compact = &mut result["simulationReport"]["compactSegments"];
    compact["times"] = json!([2, 2.5, 2.5, 3, 3, 4, 4, 5, 5, 6]);
    compact["widths"] = json!([1, 1, 1, 2, 2]);
    compact["moods"] = json!([5, 4, 3, 0, 22, 0, 23]);
    compact["efficiency"] = json!([100, 120, 110, 90, 130]);
    compact["indexes"] = json!([0, 0, 0, 0, 0]);
    let placement = json!([{"room_1_1_0":"a","room_1_1_1":"b"},{}]);
    compact["positions"] = json!([placement]);
    // Each copy forces a new run, as happens on a physical revision.
    let mut split = result.clone();
    let other = &mut split["simulationReport"]["compactSegments"];
    other["positions"] = Value::Array(vec![placement; 5]);
    other["indexes"] = json!([0, 1, 2, 3, 4]);
    enrich(&mut result, &plan).unwrap();
    enrich(&mut split, &plan).unwrap();
    assert_eq!(result["timelineData"], split["timelineData"]);
    assert_eq!(result["stability"], split["stability"]);
    let tracks = rows(&result["timelineData"], "operatorTracks");
    let a = rows(&tracks[0], "intervals");
    assert_eq!(a.len(), 2);
    assert_eq!(a[0]["efficiencyPercent"], 100.);
    assert_eq!(a[0]["startMorale"], 5.);
    assert_eq!(a[0]["endMorale"], 3.);
    assert_eq!(a[1]["status"], "exhausted");
    let b = rows(&tracks[1], "intervals");
    assert_eq!(b.len(), 1);
    assert!(b[0].get("startMorale").is_none());
    assert_eq!(b[0]["endMorale"], 23.);
    assert_eq!(
        result["stability"]["roomComparisons"][0]["firstEfficiency"],
        110.
    );
}
