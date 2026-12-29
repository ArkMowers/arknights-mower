//! Continuations owned by one scheduler. Delays inside a room operation
//! advance the physical clock synchronously without admitting a second task.
use crate::{arrangement::OpSet, model::*, plan::Request};
#[derive(Default, Clone, Copy)]
pub struct Flags {
    pub planned: bool,
    pub todo: bool,
    pub notification: bool,
}
impl Flags {
    pub fn skip(&mut self) {
        self.planned = true;
        self.todo = true;
        self.notification = true
    }
}
#[derive(Default)]
pub struct Runtime {
    pub(super) unmoved: Vec<super::release::Unmoved>,
    // The failure report includes the last five dispatched tasks in order.
    pub(super) recent: std::collections::VecDeque<(
        i64,
        crate::scheduler::task::T,
        crate::arrangement::Arrangement,
        String,
    )>,
    pub waiting: Vec<super::waiting::Wait>,
    pub detail_room: Option<Room>,
    pub retention: Option<(Vec<Op>, crate::scheduler::retention::Fingerprint)>,
    pub read_initial: bool,
    pub changed_rules: bool,
    pub initial_pending: bool,
    pub flags: Flags,
    pub error: bool,
    pub last_train: Option<i64>,
    pub last_todo: Option<i64>,
    pub last_clue: Option<i64>,
    pub drone_time: Option<i64>,
    pub reload_time: Option<i64>,
    pub return_at: Option<(i64, bool)>,
    pub last_wake: Option<i64>,
    pub planning_refresh: OpSet,
    pub issued: Vec<Request>,
    pub observed: Option<(u128, u128)>,
    pub collection: Option<Room>,
    pub run_rooms: Vec<Room>,
    pub active: Option<usize>,
}
