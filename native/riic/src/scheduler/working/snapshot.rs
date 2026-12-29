use crate::model::*;
type Target = (Slot, Op, Op);
type SlotRule = (Op, Vec<(Group, Vec<Op>)>);
#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Environment {
    pub(crate) rules: Vec<SlotRule>,
    pub(crate) occupants: Vec<(Op, Slot)>,
    pub(crate) product: Product,
    pub(crate) planned: Product,
    pub(crate) drained: Vec<(Op, Slot)>,
}

#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Evidence {
    pub(crate) id: Op,
    pub(crate) pos: Slot,
    pub(crate) sample: Option<(f64, Option<f64>)>,
    pub(crate) lower: f64,
    pub(crate) upper: f64,
    pub(crate) full: bool,
    pub(crate) workaholic: bool,
    pub(crate) excluded: bool,
    pub(crate) reserved: bool,
    pub(crate) card: Option<f64>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Snapshot {
    pub(crate) target: Target,
    pub(crate) applies: bool,
    pub(crate) list: Vec<Op>,
    pub(crate) environment: Environment,
    pub(crate) operators: Vec<Evidence>,
    pub(crate) slots: u128,
}
