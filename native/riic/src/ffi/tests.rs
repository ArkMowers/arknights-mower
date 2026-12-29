use super::*;
use serde_json::json;

fn send<'a>(session: &'a mut Session, op: u32, bytes: &[u8]) -> &'a [u8] {
    // The session owns the buffer until the next mutable call.
    unsafe {
        let input = riic_prepare(session, bytes.len());
        assert!(!input.is_null());
        ptr::copy_nonoverlapping(bytes.as_ptr(), input, bytes.len());
        let len = riic_execute(session, op);
        assert!(len > 0);
        std::slice::from_raw_parts(riic_output(session), len)
    }
}

fn input() -> Vec<u8> {
    json!({
        "plan":{"plan1":{
            "room_1_1":{"name":"贸易站","plans":[{"agent":"芬","replacement":["香草"]}]},
            "room_3_1":{"name":"发电站","plans":[]},
            "room_3_2":{"name":"发电站","plans":[]},
            "room_3_3":{"name":"发电站","plans":[]},
            "dormitory_1":{"plans":[{"agent":"Free"}]}
        }},
        "settings":{"operatorMode":"maximum","warmupDays":0,"sampleDays":1,
            "expectationMode":false,"weightMode":"custom","seed":0}
    })
    .to_string()
    .into_bytes()
}

#[test]
fn malformed_requests_return_diagnostics_without_column_views() {
    let mut session = Session::default();
    let mut request = |op, bytes: &[u8]| -> Value {
        serde_json::from_slice(send(&mut session, op, bytes)).unwrap()
    };
    assert_eq!(request(3, &input())["error"], "请先加载游戏数据");
    assert_eq!(request(0, b""), json!({"result":null}));
    assert!(request(0, b"")["error"].is_string());
    for bytes in [&b"\xff"[..], b"{}", br#"{"plan":{}}"#] {
        assert!(request(3, bytes)["error"].is_string());
    }
    let mut sample: Value = serde_json::from_slice(&input()).unwrap();
    sample["settings"]["seed"] = json!(4294967296u64);
    assert!(
        request(3, sample.to_string().as_bytes())["error"]
            .as_str()
            .unwrap()
            .contains("随机种子")
    );
}

#[test]
fn invalid_buffer_sizes_do_not_reuse_previous_input() {
    unsafe {
        let session = riic_new();
        assert!(!riic_prepare(session, 0).is_null());
        assert!(riic_prepare(session, usize::MAX).is_null());
        assert_eq!(riic_execute(session, 0), 0);
        riic_free(session);
        assert!(riic_prepare(ptr::null_mut(), 3).is_null());
        assert!(riic_output(ptr::null()).is_null());
        assert_eq!(riic_execute(ptr::null_mut(), 0), 0);
        riic_free(ptr::null_mut());
    }
}

fn sample() -> crate::Recorded {
    let engine = Engine::load_game_data(&[]).unwrap();
    let plan = engine.read_plan(&input()).unwrap();
    engine.simulate(plan, Detail::Full).unwrap()
}

#[test]
fn worker_report_preserves_summary_placements_and_numeric_column_order() {
    let mut session = Session::default();
    send(&mut session, 0, b"");
    let bytes = send(&mut session, 3, &input());
    let reply: Value = serde_json::from_slice(bytes).unwrap();
    let packet = &reply["result"];
    let packed = &packet["report"];
    let cols = session.columns.as_ref().unwrap();
    fn check<T>(descriptor: &Value, values: &[T]) {
        assert_eq!(descriptor, &json!([values.as_ptr() as usize, values.len()]));
    }
    check(&packet["times"], &cols.times);
    check(&packet["indexes"], &cols.indexes);
    check(&packet["widths"], &cols.widths);
    check(&packet["efficiency"], &cols.efficiency);
    assert_eq!(packet["moods"].as_array().unwrap().len(), cols.moods.len());
    for (i, block) in cols.moods.iter().enumerate() {
        check(&packet["moods"][i], block);
    }
    let recorded = sample();
    let cli = serde_json::to_value(&recorded).unwrap();
    let full = recorded.into_value();
    let compact = &cli["simulationReport"]["compactSegments"];
    assert!(compact["moods"][0].is_number());
    assert_eq!(compact, &full["simulationReport"]["compactSegments"]);
    assert_eq!(full["summary"], packed["summary"]);
    assert_eq!(
        packed["simulationReport"]["inputs"]["options"]["production"]["seed"],
        0
    );
    let report = &packed["simulationReport"];
    let positions = &report["compactSegments"]["positions"];
    assert_eq!(
        positions["slots"].as_array().unwrap().len(),
        crate::model::SLOTS
    );
    let work = positions["rows"][0][0].as_array().unwrap();
    assert!(!work.is_empty());
    for cell in work {
        let n = cell.as_u64().unwrap() as usize;
        let key = positions["slots"][n % crate::model::SLOTS]
            .as_str()
            .unwrap();
        assert_eq!(
            positions["operators"][n / crate::model::SLOTS],
            full["simulationReport"]["compactSegments"]["positions"][0][0][key]
        );
    }
    let production = &report["production"];
    let count = production["events"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|e| e.is_array())
        .count();
    assert!(count > 0);
    assert_eq!(production["ledger"]["entries"][1], count);
    assert_eq!(
        full["simulationReport"]["production"]["ledger"]["entries"]
            .as_array()
            .unwrap()
            .len(),
        count
    );
    assert!(packed["timelineData"]["intervalTemplates"].is_array());
}

#[test]
fn malformed_columns_do_not_form_a_successful_report() {
    let mut report = sample();
    report.columns.times.clear();
    assert!(recorded::write(&mut Vec::new(), &report).is_err());
    let mut report = sample();
    report.columns.moods[0][0] = f64::NAN;
    assert!(recorded::write(&mut Vec::new(), &report).is_err());
}
