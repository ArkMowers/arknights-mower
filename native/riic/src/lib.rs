//! Offline Scheduling Plan income simulation.

mod api;
pub mod arrangement;
pub mod catalog;
pub mod conditions;
pub mod display;
pub mod engine;
pub mod matching;
pub mod model;
pub mod plan;
pub mod production;
pub mod scheduler;
pub mod skills;
pub use api::{Engine, Recorded};
pub use engine::Detail;
pub use plan::Plan;
mod ffi;
pub mod inputs;
pub mod validation;
