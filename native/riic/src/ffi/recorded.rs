//! Expose each column as a byte offset and element count in the same Wasm
//! instance. Session owns the vectors until the Worker has copied its blocks.
//! A native CLI report uses normal serialization and never includes addresses.
use crate::Recorded;
use serde::Serialize;

const INVALID: &str = "演算分段数据格式不兼容";

#[derive(Serialize)]
struct View(usize, usize);

fn view<T>(values: &[T]) -> View {
    View(values.as_ptr() as usize, values.len())
}

#[derive(Serialize)]
struct Packet<T> {
    report: T,
    times: View,
    indexes: View,
    widths: View,
    moods: Vec<View>,
    efficiency: View,
}

pub(super) fn write(bytes: &mut Vec<u8>, recorded: &Recorded) -> Result<(), String> {
    let columns = &recorded.columns;
    let packet = &recorded.metadata["simulationReport"]["compactSegments"];
    let positions = columns.positions.as_ref().ok_or(INVALID)?.len();
    let rooms = packet["rooms"].as_array().ok_or(INVALID)?.len();
    let operators = packet["operators"].as_array().ok_or(INVALID)?.len();
    let n = columns.indexes.len();
    if n.checked_mul(2) != Some(columns.times.len())
        || n != columns.widths.len()
        || n.checked_mul(rooms) != Some(columns.efficiency.len())
        || columns
            .indexes
            .iter()
            .any(|&index| index as usize >= positions)
        || columns
            .widths
            .iter()
            .any(|&width| width as usize > operators)
        || columns
            .widths
            .iter()
            .map(|&width| u64::from(width))
            .sum::<u64>()
            != columns
                .moods
                .iter()
                .map(|block| block.len() as u64)
                .sum::<u64>()
        || columns
            .times
            .iter()
            .chain(columns.moods.iter().flatten())
            .chain(&columns.efficiency)
            .any(|x| !x.is_finite())
    {
        return Err(INVALID.into());
    }
    super::write_result(
        bytes,
        Packet {
            report: recorded.packet_metadata(),
            times: view(&columns.times),
            indexes: view(&columns.indexes),
            widths: view(&columns.widths),
            moods: columns.moods.iter().map(|values| view(values)).collect(),
            efficiency: view(&columns.efficiency),
        },
    )
}
