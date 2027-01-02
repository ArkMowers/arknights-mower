//! Offline presentation data for a full income report.
//!
//! The compact sample is authoritative. Keep it intact for further analysis
//! while computing the timeline and stability comparison in a single pass.
use crate::{catalog::GameData, engine::record::Columns, plan::Plan, production::ProductionLog};
use serde_json::Value;

mod compact;
mod events;
mod names;
mod stability;
mod timeline;
pub use timeline::Timeline;

pub(crate) fn facility_label(r: crate::model::Room, kind: crate::model::Kind) -> String {
    names::facility(r, kind)
}

fn rows<'a>(record: &'a Value, field: &str) -> &'a [Value] {
    record[field]
        .as_array()
        .map(Vec::as_slice)
        .unwrap_or_default()
}
fn string<'a>(record: &'a Value, field: &str) -> &'a str {
    record[field].as_str().unwrap_or("")
}

fn operator_name<'a>(game: &'a GameData, id: &'a str) -> &'a str {
    match id {
        "Free" | "free" => "Free",
        "Current" | "current" => "Current",
        _ if id.starts_with("mower-dorm-filler:") => "填充干员",
        _ => game.resolve(id).map_or(id, |op| game.name(op)),
    }
}

// Number strings occur in interval identifiers and event details. Use the
// same fixed/exponent cutoffs as ECMAScript Number::toString.
fn number(value: f64) -> String {
    if value == 0. {
        return "0".into();
    }
    let s = Value::from(value).to_string();
    if let Some((mantissa, e)) = s.split_once('e')
        && let Ok(power @ -6..=20) = e.parse::<i32>()
    {
        let digits = mantissa.trim_start_matches('-').replace('.', "");
        let sign = if value < 0. { "-" } else { "" };
        if power < 0 {
            return format!("{sign}0.{}{digits}", "0".repeat((-power - 1) as usize));
        }
        let n = power as usize + 1;
        if n >= digits.len() {
            return format!("{sign}{digits}{}", "0".repeat(n - digits.len()));
        }
        return format!("{sign}{}.{}", &digits[..n], &digits[n..]);
    }
    s.strip_suffix(".0").unwrap_or(&s).into()
}

/// Attach the four views used by the dashboard to a successful full report.
/// The production ledger provides the order distribution directly.
pub fn enrich(result: &mut Value, plan: &Plan) -> Result<(), String> {
    if result["success"] == false {
        return Ok(());
    }
    use serde::Deserialize;
    let columns = Columns::deserialize(&result["simulationReport"]["compactSegments"])
        .map_err(|e| e.to_string())?;
    enrich_recorded(result, plan, &columns, None)
}

pub(crate) fn enrich_recorded(
    result: &mut Value,
    plan: &Plan,
    columns: &Columns,
    production: Option<&ProductionLog>,
) -> Result<(), String> {
    let timeline = build_views(result, plan, columns, production)?;
    result["timelineData"] = timeline.into_value();
    Ok(())
}

/// Leave the timeline field in order for the report serializer to fill in.
pub(crate) fn build_recorded(
    result: &mut Value,
    plan: &Plan,
    columns: &Columns,
    production: &ProductionLog,
) -> Result<Timeline, String> {
    build_views(result, plan, columns, Some(production))
}

fn build_views(
    result: &mut Value,
    plan: &Plan,
    columns: &Columns,
    production: Option<&ProductionLog>,
) -> Result<Timeline, String> {
    let report = &result["simulationReport"];
    let warmup = report["assumptions"]["warmupHours"]
        .as_f64()
        .unwrap_or(plan.warmup);
    let (data, stability) = timeline::build(report, plan, warmup, columns)?;
    let (log, rooms) = events::log(report, &plan.game, warmup, production);
    result["timelineData"] = Value::Null;
    result["stability"] = stability;
    result["eventLog"] = log;
    result["droneRooms"] = rooms;
    Ok(data)
}

#[cfg(test)]
mod tests;
