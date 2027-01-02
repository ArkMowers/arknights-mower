//! Alpha task protection from mowerShiftProtection.ts (MIT).
//! incomeRequest fixes schedulingModel to mower-alpha. Its bed preflight
//! always accepts the prepared arrangement without any relocation. The
//! task owns that arrangement already, so dispatch can use it in place.
use super::task::{T, Task};

pub fn protected(t: &Task) -> bool {
    !t.plan.is_empty()
        && matches!(
            t.kind,
            T::Off | T::On | T::Exhaust | T::Correction | T::Reorder | T::Fill | T::Empty
        )
}
