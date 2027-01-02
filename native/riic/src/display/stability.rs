use super::compact::Sample;
use crate::model::*;
use serde_json::{Value, json};

pub struct Stability<'a> {
    windows: [(f64, f64); 2],
    rooms: &'a [Room],
    efficiencies: [[f64; 2]; ROOMS],
    workers: Vec<[f64; 2]>,
    observed: bool,
}

impl<'a> Stability<'a> {
    pub fn new(start: f64, end: f64, rooms: &'a [Room], n: usize) -> Self {
        let middle = (start + end) / 2.;
        Self {
            windows: [(start, middle), (middle, end)],
            rooms,
            efficiencies: [[0.; 2]; ROOMS],
            workers: vec![[0.; 2]; n],
            observed: false,
        }
    }
    pub fn record(&mut self, sample: &Sample) {
        for (half, (from, to)) in self.windows.iter().copied().enumerate() {
            let dt = sample.end.min(to) - sample.start.max(from);
            if dt <= 0. {
                continue;
            }
            self.observed = true;
            for &r in self.rooms {
                self.efficiencies[r][half] += sample.efficiency[r].unwrap_or(0.) * dt;
            }
            for &i in &sample.placement.working {
                self.workers[i][half] += dt;
            }
        }
    }
    pub fn finish(&self, report: &Value) -> Value {
        let hours = self.windows[0].1 - self.windows[0].0;
        let mut rooms = Vec::new();
        let mut delta = 0f64;
        if hours > 0. && self.observed {
            for &r in self.rooms {
                let [a, b] = self.efficiencies[r];
                rooms.push(json!({"roomId":ROOM_IDS[r],"firstEfficiency":a/hours,"secondEfficiency":b/hours}))
            }
            for [a, b] in &self.workers {
                delta = delta.max((b - a).abs() / hours);
            }
        }
        let mut out =
            json!({"halfHours":hours,"roomComparisons":rooms,"maxWorkFractionDifference":delta});
        let sample = &report["production"]["sampleDrones"];
        if let (Some(begin), Some(end)) = (sample["opening"].as_f64(), sample["closing"].as_f64()) {
            out["drones"] = sample.clone();
            out["drones"]["change"] = (end - begin).into();
        }
        out
    }
}
