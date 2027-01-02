use super::Input;
use crate::model::{Op, Product, ROOM_IDS, Room, dorm};
use smallvec::SmallVec;

pub(super) const INVENTORY: [&str; 6] = [
    "赤金",
    "源石碎片",
    "固源岩",
    "装置",
    "龙门币",
    "全部经验（计算）",
];

#[derive(Copy, Clone, Debug, PartialEq)]
pub(super) enum Value<'a> {
    Null,
    Bool(bool),
    Number(f64),
    Text(&'a str),
    Date(i64),
}

use Value::{Bool, Date, Null, Number, Text};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(super) enum Field {
    Working(bool),
    Resting(bool),
    CurrentRoom,
    CurrentIndex,
    Room,
    Index,
    Mood,
    CurrentMood,
    UpperLimit,
    LowerLimit,
    Group,
    Workaholic,
    ExhaustRequire,
    RestInFull,
    OperatorType,
    RestingPriority,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(super) enum Comparison {
    Equal,
    NotEqual,
    Is,
    IsNot,
    In,
    NotIn,
    Less,
    Greater,
    AtMost,
    AtLeast,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(super) enum Infix {
    And,
    Or,
    Add,
    Subtract,
    Multiply,
    Divide,
    Power,
}

impl Value<'_> {
    pub(super) fn truth(self) -> bool {
        match self {
            Null => false,
            Bool(v) => v,
            Number(n) => n != 0. && !n.is_nan(),
            Text(s) => !s.is_empty(),
            Date(_) => true,
        }
    }
    fn number(self) -> Result<f64, String> {
        match self {
            Number(n) => Ok(n),
            Bool(v) => Ok(if v { 1. } else { 0. }),
            _ => Err("比较/算术运算需要数字".into()),
        }
    }
    fn compare(self, op: Comparison, other: Self) -> Result<bool, String> {
        use Comparison::*;
        match op {
            Is | IsNot => Ok((self == other) == (op == Is)),
            Equal | NotEqual => {
                let equal = match (self, other) {
                    (Number(_) | Bool(_), Number(_) | Bool(_)) => {
                        self.number()? == other.number()?
                    }
                    _ => self == other,
                };
                Ok(equal == (op == Equal))
            }
            In | NotIn => match (self, other) {
                (Text(a), Text(b)) => Ok(b.contains(a) == (op == In)),
                _ => Err("成员比较仅支持字符串".into()),
            },
            Less => Ok(self.number()? < other.number()?),
            Greater => Ok(self.number()? > other.number()?),
            AtMost => Ok(self.number()? <= other.number()?),
            AtLeast => Ok(self.number()? >= other.number()?),
        }
    }
}

fn finite(n: f64) -> Result<Value<'static>, String> {
    if n.is_finite() {
        Ok(Number(n))
    } else {
        Err("条件运算结果不是有限数".into())
    }
}

#[derive(Clone, Debug)]
pub(super) enum Expr {
    Num(f64, bool),
    Boolean(bool),
    None,
    String(String),
    Party,
    Worker(Op, String, Field),
    GroupMood(String, bool),
    Inventory(usize),
    Product(Room),
    ProductCount(Option<Product>),
    Maintenance(Option<(Comparison, f64)>),
    Function(String, Vec<Expr>),
    Sign(f64, Box<Expr>),
    Not(bool, Box<Expr>),
    // Keep chains flat so that a long sum uses no extra recursion.
    Chain(Box<Expr>, Vec<(Infix, Expr)>),
    Comparison(Box<Expr>, Vec<(Comparison, Expr)>),
}

impl Expr {
    pub(super) fn eval<'a>(&'a self, input: &'a impl Input) -> Result<Value<'a>, String> {
        Ok(match self {
            Self::Num(n, _) => Number(*n),
            Self::Boolean(b) => Bool(*b),
            Self::None => Null,
            Self::String(s) => Text(s),
            Self::Party => input.party_time().map(Date).unwrap_or(Null),
            Self::Worker(id, name, field) => {
                let room = |r| ROOM_IDS.get(r).copied().unwrap_or("");
                match *field {
                    Field::Resting(expected) => Bool(dorm(input.worker_room(*id)) == expected),
                    Field::Working(expected) => {
                        let r = input.worker_room(*id);
                        Bool((r < ROOM_IDS.len() && !dorm(r)) == expected)
                    }
                    Field::CurrentRoom => Text(room(input.worker_room(*id))),
                    Field::CurrentIndex => Number(input.worker(*id).current_index as f64),
                    Field::Room => Text(room(input.worker(*id).room)),
                    Field::Index => Number(input.worker(*id).index as f64),
                    Field::Mood => Number(input.worker(*id).mood),
                    Field::CurrentMood => Number(
                        input
                            .worker_current_mood(*id)
                            .ok_or_else(|| format!("缺少 {name} 的心情"))?,
                    ),
                    Field::UpperLimit => Number(input.worker(*id).upper_limit),
                    Field::LowerLimit => Number(input.worker(*id).lower_limit),
                    Field::Group => Text(input.worker(*id).group),
                    Field::Workaholic => Bool(input.worker(*id).workaholic),
                    Field::ExhaustRequire => Bool(input.worker(*id).exhaust_require),
                    Field::RestInFull => Bool(input.worker(*id).rest_in_full),
                    Field::OperatorType => Text(input.worker(*id).operator_type),
                    Field::RestingPriority => Text(input.worker(*id).resting_priority),
                }
            }
            Self::GroupMood(name, max) => Number(input.group_mood(name, *max)?),
            Self::Inventory(i) => {
                let n = input
                    .inventory()
                    .ok_or("缺少库存状态；请预设初始物品数量")?[*i];
                if !n.is_finite() || n < 0. {
                    return Err(format!("库存数量必须为非负有限数：{}", INVENTORY[*i]));
                }
                Number(n)
            }
            Self::Product(room) => match input.products().ok_or("缺少设施产物状态")?.get(*room)
            {
                None | Some(Product::None) => Null,
                Some(p) => Text(p.raw()),
            },
            Self::ProductCount(filter) => {
                let products = input.products().ok_or("缺少设施产物状态")?;
                let count = match filter {
                    Some(p) => products.iter().filter(|v| *v == p).count(),
                    None => products
                        .iter()
                        .filter(|&&v| v != Product::None)
                        .fold(0u8, |mask, &p| mask | (1u8 << (p as u8)))
                        .count_ones() as usize,
                };
                Number(count as f64)
            }
            Self::Maintenance(check) => {
                if let Some((cmp, hours)) = check {
                    let duration = input.maintenance_duration().unwrap_or(0.);
                    if !duration.is_finite()
                        || duration <= 0.
                        || !Number(duration).compare(*cmp, Number(*hours))?
                    {
                        return Ok(Number(f64::INFINITY));
                    }
                }
                let t = input.maintenance_start().unwrap_or(f64::INFINITY) - input.time();
                Number(if t > 0. { t } else { f64::INFINITY })
            }
            Self::Sign(s, x) => Number(*s * x.eval(input)?.number()?),
            Self::Not(odd, x) => Bool(*odd != x.eval(input)?.truth()),
            Self::Comparison(first, rest) => {
                let mut a = first.eval(input)?;
                for (op, rhs) in rest {
                    let b = rhs.eval(input)?;
                    if !a.compare(*op, b)? {
                        return Ok(Bool(false));
                    }
                    a = b;
                }
                Bool(true)
            }
            Self::Chain(first, rest) => {
                let mut a = first.eval(input)?;
                for (op, rhs) in rest {
                    if matches!(op, Infix::And | Infix::Or) {
                        if a.truth() == (*op == Infix::And) {
                            a = rhs.eval(input)?;
                        }
                    } else {
                        let b = rhs.eval(input)?;
                        let (x, y) = (a.number()?, b.number()?);
                        a = finite(match op {
                            Infix::Add => x + y,
                            Infix::Subtract => x - y,
                            Infix::Multiply => x * y,
                            Infix::Divide => x / y,
                            Infix::Power => x.powf(y),
                            Infix::And | Infix::Or => unreachable!(),
                        })?;
                    }
                }
                a
            }
            Self::Function(name, args) => {
                // List calls eagerly evaluate every argument, including any/all.
                let mut values = SmallVec::<[Value<'_>; 8]>::new();
                for arg in args {
                    values.push(arg.eval(input)?);
                }
                match name.as_str() {
                    "abs" => Number(values[0].number()?.abs()),
                    "any" => Bool(values.iter().any(|v| v.truth())),
                    "all" => Bool(values.iter().all(|v| v.truth())),
                    "sum" => finite(
                        values
                            .iter()
                            .try_fold(0., |s, x| x.number().map(|n| s + n))?,
                    )?,
                    _ => {
                        let mut best = values[0];
                        for &v in &values[1..] {
                            let keep = match (best, v) {
                                (Text(a), Text(b)) => {
                                    let order = a.encode_utf16().cmp(b.encode_utf16());
                                    if name == "max" {
                                        order.is_ge()
                                    } else {
                                        order.is_le()
                                    }
                                }
                                _ => best.compare(
                                    if name == "max" {
                                        Comparison::AtLeast
                                    } else {
                                        Comparison::AtMost
                                    },
                                    v,
                                )?,
                            };
                            if !keep {
                                best = v;
                            }
                        }
                        best
                    }
                }
            }
        })
    }
}
