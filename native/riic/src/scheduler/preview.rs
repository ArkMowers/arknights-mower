//! Distinguish unachievable requests, a missing resource and an invalid plan.
//! Only an observed change may release retained work after a failed preview.
use super::{correction, data::Data};
use crate::{
    arrangement::Arrangement,
    model::{Op, Room},
};

#[derive(Debug)]
pub enum Preview {
    Invalid(String),
    Blocked(String),
    Resource(String, Vec<Op>),
    Departure(Box<correction::Blocked>),
    Retention {
        names: Vec<Op>,
        rooms: Vec<Room>,
        proof: Option<Box<Proof>>,
    },
}
pub struct Proof {
    pub rules: Data,
    pub intent: Arrangement,
}
impl std::fmt::Debug for Proof {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Proof")
            .field("selection", &self.rules.selection)
            .field("intent", &self.intent)
            .finish()
    }
}
impl Preview {
    pub fn reason(&self) -> &str {
        match self {
            Self::Invalid(s) | Self::Blocked(s) | Self::Resource(s, _) => s,
            Self::Departure(_) => "副表下班干员尚无可用恢复床位，保留原任务",
            Self::Retention { .. } => "副表宿舍保留安排尚无可用床位，保留原任务",
        }
    }
    pub fn resource(&self) -> bool {
        matches!(
            self,
            Self::Resource(..) | Self::Retention { .. } | Self::Departure(_)
        )
    }
}
impl From<String> for Preview {
    fn from(s: String) -> Self {
        Self::Invalid(s)
    }
}
impl From<Box<correction::Blocked>> for Preview {
    fn from(b: Box<correction::Blocked>) -> Self {
        Self::Departure(b)
    }
}
impl std::fmt::Display for Preview {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.reason())
    }
}
impl std::error::Error for Preview {}
