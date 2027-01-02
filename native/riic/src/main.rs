//! Offline CLI for direct comparison with the worker's request and result.
use mower_riic::{Detail, Engine, Recorded, engine::Simulation};
use serde_json::json;
use std::{
    io::{self, Read, Write},
    time::Instant,
};

fn calculate(full: bool) -> Result<Recorded, String> {
    let started = Instant::now();
    let mut input = Vec::new();
    io::stdin()
        .read_to_end(&mut input)
        .map_err(|e| e.to_string())?;
    let plan = Engine::load_game_data(&[])?.read_plan(&input)?;
    let mut sim = Simulation::new(plan, if full { Detail::Full } else { Detail::Score })?;
    let start = Instant::now();
    if let Err(problem) = sim.run() {
        return Ok(Recorded {
            metadata: sim.incomplete(Some(&problem)),
            ..Default::default()
        });
    }
    let done = Instant::now();
    let result = sim.recorded()?;
    if std::env::args().any(|arg| arg == "--timing") {
        eprintln!(
            "{}",
            json!({"steps":sim.steps,"coreMs":(done-start).as_secs_f64()*1000.,"initializeMs":(start-started).as_secs_f64()*1000.,"reportMs":done.elapsed().as_secs_f64()*1000.})
        );
    }
    Ok(result)
}
fn main() {
    let full = std::env::args().any(|arg| arg == "--full");
    let result = calculate(full).unwrap_or_else(|e| Recorded {
        metadata: json!({"success":false,"error":e}),
        ..Default::default()
    });
    let mut stdout = io::BufWriter::with_capacity(256 * 1024, io::stdout().lock());
    let success = result.metadata["success"] == true;
    let written = serde_json::to_writer(&mut stdout, &result).map_err(|e| e.to_string());
    if let Err(problem) = written.and_then(|()| stdout.flush().map_err(|e| e.to_string())) {
        eprintln!("{problem}");
        std::process::exit(1)
    }
    if !success {
        std::process::exit(1)
    }
}
