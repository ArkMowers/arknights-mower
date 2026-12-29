//! Parse the calculator's condition language. Tree nodes serialize before
//! tokenization, so both saved trees and user-entered strings share precedence.
use super::{
    Expr, GameData, Op, Value,
    expression::{Comparison, Field, INVENTORY, Infix},
};
use crate::model::{NONE, Product, room_id};

#[derive(Default)]
pub(super) struct Dependencies {
    pub ops: Vec<Op>,
    pub mood: bool,
    pub inventory: bool,
    pub product: bool,
    pub maintenance: bool,
    pub mastery: bool,
    pub crafting: bool,
    pub other: bool,
}

const LIMIT: &str = "条件文本超过限制";
const FUNCTIONS: [&str; 6] = ["max", "min", "sum", "any", "all", "abs"];
const QUERIES: [&str; 11] = [
    "major_maintenance_remaining_hours",
    "group_min_mood",
    "group_max_mood",
    "facility_has_crafting_plan",
    "facility_has_mastery_plan",
    "facility_is_training",
    "facility_is_protected",
    "inventory_count",
    "facility_product_count",
    "facility_product_type_count",
    "facility_product",
];
fn numeric_comparison(text: &str) -> Option<Comparison> {
    Some(match text {
        "==" => Comparison::Equal,
        "!=" => Comparison::NotEqual,
        "<" => Comparison::Less,
        ">" => Comparison::Greater,
        "<=" => Comparison::AtMost,
        ">=" => Comparison::AtLeast,
        _ => return None,
    })
}
fn facility(s: &str) -> bool {
    room_id(s).is_some() || matches!(s, "gaming_1" | "gaming_2" | "gaming_3")
}
fn product(s: &str) -> Option<Product> {
    Product::parse(s).filter(|p| *p != Product::None && p.raw() == s)
}

fn serialize(value: &Value, depth: usize, nodes: &mut usize) -> Result<String, String> {
    *nodes += 1;
    if depth > 32 || *nodes > 512 {
        return Err("条件树超过限制".into());
    }
    let s = match value {
        Value::String(s) => s.clone(),
        Value::Bool(v) => {
            if *v {
                "True".into()
            } else {
                "False".into()
            }
        }
        Value::Number(n) => {
            let x = n.as_f64().ok_or("条件必须为表达式树")?;
            if x == 0. {
                "0".into()
            } else if (1e-6..1e21).contains(&x.abs()) {
                x.to_string()
            } else {
                format!("{x:e}")
            }
        }
        Value::Object(obj) if obj.contains_key("function") => {
            let name = value["function"].as_str().unwrap_or("");
            let args = value["args"]
                .as_array()
                .map(Vec::as_slice)
                .unwrap_or_default();
            if !FUNCTIONS.contains(&name) || args.is_empty() {
                return Err("不支持的函数或参数为空".into());
            }
            if name == "abs" && args.len() != 1 {
                return Err("abs 条件只接受一项参数".into());
            }
            let mut list = String::new();
            for (index, arg) in args.iter().enumerate() {
                if index > 0 {
                    list.push_str(", ");
                }
                list.push_str(&serialize(arg, depth + 1, nodes)?);
                if list.len() > 80000 {
                    return Err(LIMIT.into());
                }
            }
            if matches!(name, "sum" | "any" | "all")
                || matches!(name, "min" | "max") && args.len() == 1
            {
                format!("{name}([{list}])")
            } else {
                format!("{name}({list})")
            }
        }
        Value::Object(_) => {
            let empty = Value::String(String::new());
            let mut item = |k: &str| {
                serialize(
                    if value[k].is_null() {
                        &empty
                    } else {
                        &value[k]
                    },
                    depth + 1,
                    nodes,
                )
            };
            format!(
                "({} {} {})",
                item("left")?,
                item("operator")?,
                item("right")?
            )
        }
        _ => return Err("条件必须为表达式树".into()),
    };
    if s.encode_utf16().count() > 20000 {
        return Err(LIMIT.into());
    }
    Ok(s)
}

#[derive(Debug, Clone, Copy)]
enum Kind<'a> {
    Symbol,
    Number(f64),
    Text,
    Bool(bool),
    Null,
    Worker(&'a str, Field),
    Query(&'a str),
    Party,
}

#[derive(Debug, Clone, Copy)]
struct Token<'a> {
    text: &'a str,
    kind: Kind<'a>,
}

fn word(s: &str) -> &str {
    &s[..s
        .bytes()
        .take_while(|b| b.is_ascii_alphanumeric() || *b == b'_')
        .count()]
}
fn worker(s: &str) -> Option<Token<'_>> {
    let tail = s.strip_prefix("op_data.operators[")?;
    if !tail.starts_with(['\'', '"']) {
        return None;
    }
    let tail = &tail[1..];
    let end = tail.find(['\'', '"', '[', ']'])?;
    if end == 0 || !tail[end..].starts_with(['\'', '"']) {
        return None;
    }
    let after = tail[end + 1..].strip_prefix("].")?;
    let member = word(after);
    let method = after[member.len()..].starts_with("()");
    let (field, extra) = match member {
        "is_working" if method => (Field::Working(true), 2),
        "is_resting" if method => (Field::Resting(true), 2),
        "current_mood" if method => (Field::CurrentMood, 2),
        "current_room" => (Field::CurrentRoom, 0),
        "current_index" => (Field::CurrentIndex, 0),
        "room" => (Field::Room, 0),
        "index" => (Field::Index, 0),
        "mood" => (Field::Mood, 0),
        "upper_limit" => (Field::UpperLimit, 0),
        "lower_limit" => (Field::LowerLimit, 0),
        "group" => (Field::Group, 0),
        "workaholic" => (Field::Workaholic, 0),
        "exhaust_require" => (Field::ExhaustRequire, 0),
        "rest_in_full" => (Field::RestInFull, 0),
        "operator_type" => (Field::OperatorType, 0),
        "resting_priority" => (Field::RestingPriority, 0),
        _ => return None,
    };
    Some(Token {
        text: &s[..s.len() - after.len() + member.len() + extra],
        kind: Kind::Worker(&tail[..end], field),
    })
}
fn numeric(s: &str) -> Option<Token<'_>> {
    let digits = |start| s[start..].bytes().take_while(u8::is_ascii_digit).count();
    let mut i = digits(0);
    if s[i..].starts_with('.') {
        i += 1 + digits(i + 1);
    }
    if i == 0 || &s[..i] == "." {
        return None;
    }
    if s[i..].starts_with(['e', 'E']) {
        let start = i + 1 + usize::from(s[i + 1..].starts_with(['-', '+']));
        let n = digits(start);
        if n > 0 {
            i = start + n;
        }
    }
    let text = &s[..i];
    let v = text.parse::<f64>().ok()?;
    v.is_finite().then_some(Token {
        text,
        kind: Kind::Number(v),
    })
}
fn one(s: &str) -> Option<Token<'_>> {
    if let Some(tail) = s.strip_prefix("op_data.") {
        if let Some(token) = worker(s) {
            return Some(token);
        }
        let field = word(tail);
        let kind = if field == "party_time" {
            Kind::Party
        } else if QUERIES.contains(&field) {
            Kind::Query(field)
        } else {
            return None;
        };
        return Some(Token {
            text: &s[..s.len() - tail.len() + field.len()],
            kind,
        });
    }
    if s.starts_with(['\'', '"']) {
        let quote = s.as_bytes()[0];
        let mut it = s.bytes().enumerate().skip(1);
        while let Some((i, b)) = it.next() {
            if b == quote {
                return Some(Token {
                    text: &s[..=i],
                    kind: Kind::Text,
                });
            }
            if b == b'\\' {
                if s[i + 1..].starts_with(['\n', '\r', '\u{2028}', '\u{2029}']) {
                    return None;
                }
                it.next();
            }
        }
        return None;
    }
    if s.starts_with('.') || s.as_bytes()[0].is_ascii_digit() {
        return numeric(s);
    }
    for symbol in [
        "==", "!=", "<=", ">=", "**", "<", ">", "+", "*", "/", "(", ")", ",", "[", "]", "-",
    ] {
        if s.starts_with(symbol) {
            return Some(Token {
                text: symbol,
                kind: Kind::Symbol,
            });
        }
    }
    let text = word(s);
    let kind = match text {
        "and" | "or" | "not" | "is" | "in" => Kind::Symbol,
        "True" | "False" => Kind::Bool(text == "True"),
        "None" => Kind::Null,
        _ if FUNCTIONS.contains(&text) => Kind::Symbol,
        _ if facility(text) || product(text).is_some() => Kind::Text,
        _ => return None,
    };
    Some(Token { text, kind })
}

fn tokenize(mut s: &str) -> Result<Vec<Token<'_>>, String> {
    let mut tokens = Vec::new();
    let whitespace = |c: char| c == '\u{feff}' || (c.is_whitespace() && c != '\u{85}');
    s = s.trim_matches(whitespace);
    while !s.is_empty() {
        if tokens.len() == 1024 {
            return Err(LIMIT.into());
        }
        let token = one(s).ok_or_else(|| {
            let excerpt: Vec<_> = s.encode_utf16().take(120).collect();
            format!("不支持的条件 {}", String::from_utf16_lossy(&excerpt))
        })?;
        tokens.push(token);
        s = s[token.text.len()..].trim_start_matches(whitespace);
    }
    Ok(tokens)
}

fn unquote(text: &str) -> String {
    if !text.starts_with(['\'', '"']) {
        return text.into();
    }
    let mut s = String::new();
    let mut chars = text[1..text.len() - 1].chars();
    while let Some(c) = chars.next() {
        if c != '\\' {
            s.push(c);
            continue;
        }
        match chars.next() {
            Some('n') => s.push('\n'),
            Some('t') => s.push('\t'),
            Some('r') => s.push('\r'),
            Some(c @ ('"' | '\'' | '\\')) => s.push(c),
            Some(c) => {
                s.push('\\');
                s.push(c);
            }
            None => s.push('\\'),
        }
    }
    s
}

pub(super) fn compile(game: &GameData, trigger: &Value) -> Result<(Expr, Dependencies), String> {
    let source = serialize(trigger, 0, &mut 0)?;
    let mut parser = Parser {
        game,
        tokens: tokenize(&source)?,
        i: 0,
        deps: Dependencies::default(),
    };
    let expr = if parser.tokens.is_empty() {
        Expr::Boolean(false)
    } else {
        parser.expression(0, 0)?
    };
    if parser.i != parser.tokens.len() {
        return Err(format!("条件存在未解析内容 {}", parser.peek()));
    }
    Ok((expr, parser.deps))
}

struct Parser<'a> {
    game: &'a GameData,
    tokens: Vec<Token<'a>>,
    i: usize,
    deps: Dependencies,
}

impl<'a> Parser<'a> {
    fn peek(&self) -> &'a str {
        self.tokens.get(self.i).map(|t| t.text).unwrap_or("")
    }
    fn next(&mut self) -> Option<Token<'a>> {
        let t = self.tokens.get(self.i).copied()?;
        self.i += 1;
        Some(t)
    }
    fn take(&mut self, text: &str) -> bool {
        if self.peek() != text {
            return false;
        }
        self.i += 1;
        true
    }

    fn expression(&mut self, level: u8, depth: usize) -> Result<Expr, String> {
        if level == 6 {
            return self.unary(depth);
        }
        if level == 2 {
            let start = self.i;
            while self.take("not") {}
            let n = self.i - start;
            let operand = self.expression(3, depth)?;
            return Ok(if n == 0 {
                operand
            } else {
                Expr::Not(!n.is_multiple_of(2), Box::new(operand))
            });
        }
        let first = self.expression(level + 1, depth)?;
        if level == 3 {
            return self.comparison(first, depth);
        }
        let mut rest = Vec::new();
        loop {
            let op = match (level, self.peek()) {
                (0, "or") => Infix::Or,
                (1, "and") => Infix::And,
                (4, "+") => Infix::Add,
                (4, "-") => Infix::Subtract,
                (5, "*") => Infix::Multiply,
                (5, "/") => Infix::Divide,
                _ => break,
            };
            self.i += 1;
            rest.push((op, self.expression(level + 1, depth)?));
        }
        Ok(if rest.is_empty() {
            first
        } else {
            Expr::Chain(Box::new(first), rest)
        })
    }

    fn comparison(&mut self, mut first: Expr, depth: usize) -> Result<Expr, String> {
        let mut rest = Vec::new();
        loop {
            let op = if self.take("is") {
                if self.take("not") {
                    Comparison::IsNot
                } else {
                    Comparison::Is
                }
            } else if self.take("not") {
                if !self.take("in") {
                    return Err("not 后缺少 in".into());
                }
                Comparison::NotIn
            } else if self.take("in") {
                Comparison::In
            } else if let Some(op) = numeric_comparison(self.peek()) {
                self.i += 1;
                op
            } else {
                break;
            };
            rest.push((op, self.expression(4, depth)?));
        }
        if rest.is_empty() {
            return Ok(first);
        }
        // Saved triggers often compare a placement predicate with True.
        // Only fold a single comparison of two known booleans. Chained
        // comparisons must keep their middle operand's original value.
        if let Expr::Worker(_, _, Field::Working(expected) | Field::Resting(expected)) = &mut first
            && let [(op, Expr::Boolean(rhs))] = rest.as_slice()
            && matches!(
                op,
                Comparison::Equal | Comparison::NotEqual | Comparison::Is | Comparison::IsNot
            )
        {
            let equal = matches!(op, Comparison::Equal | Comparison::Is);
            if equal != *rhs {
                *expected = !*expected;
            }
            return Ok(first);
        }
        Ok(Expr::Comparison(Box::new(first), rest))
    }

    fn unary(&mut self, depth: usize) -> Result<Expr, String> {
        if depth >= 64 {
            return Err("条件嵌套超过限制".into());
        }
        if matches!(self.peek(), "+" | "-") {
            let sign = if self.next().unwrap().text == "+" {
                1.
            } else {
                -1.
            };
            let start = self.i;
            let inner = self.unary(depth + 1)?;
            if self.i == start + 1
                && let Expr::Num(n, true) = inner
            {
                return Ok(Expr::Num(sign * n, true));
            }
            return Ok(Expr::Sign(sign, Box::new(inner)));
        }
        let left = self.atom(depth + 1)?;
        if !self.take("**") {
            return Ok(left);
        }
        let rhs = self.unary(depth + 1)?;
        if !matches!(rhs,Expr::Num(n,true) if (0.0..=64.).contains(&n)) {
            return Err("幂运算指数必须是 0 到 64 的整数常量".into());
        }
        Ok(Expr::Chain(Box::new(left), vec![(Infix::Power, rhs)]))
    }

    fn atom(&mut self, depth: usize) -> Result<Expr, String> {
        if depth >= 64 {
            return Err("条件嵌套超过限制".into());
        }
        if self.take("(") {
            if self.take(")") {
                return Ok(Expr::Boolean(false));
            }
            let e = self.expression(0, depth + 1)?;
            if !self.take(")") {
                return Err("条件括号不完整".into());
            }
            return Ok(e);
        }
        let token = self.next().ok_or("不支持的条件 空操作数")?;
        Ok(match token.kind {
            Kind::Number(v) => Expr::Num(v, token.text.bytes().all(|c| c.is_ascii_digit())),
            Kind::Bool(v) => Expr::Boolean(v),
            Kind::Null => Expr::None,
            Kind::Text => Expr::String(unquote(token.text)),
            Kind::Worker(name, field) => {
                let op = self
                    .game
                    .resolve(name)
                    .ok_or_else(|| format!("未知干员 {name}"))?;
                if !self.deps.ops.contains(&op) {
                    self.deps.ops.push(op);
                }
                self.deps.other |= !matches!(
                    field,
                    Field::Working(_)
                        | Field::Resting(_)
                        | Field::CurrentMood
                        | Field::CurrentRoom
                        | Field::CurrentIndex
                        | Field::Room
                        | Field::Index
                        | Field::Mood
                );
                self.deps.mood |= field == Field::CurrentMood;
                Expr::Worker(op, name.into(), field)
            }
            Kind::Party => {
                self.deps.other = true;
                Expr::Party
            }
            Kind::Query(member) => {
                self.deps.other = true;
                self.query(member)?
            }
            Kind::Symbol if FUNCTIONS.contains(&token.text) => self.call(token.text, depth + 1)?,
            _ => return Err(format!("不支持的条件 {}", token.text)),
        })
    }

    fn call(&mut self, name: &str, depth: usize) -> Result<Expr, String> {
        if !self.take("(") {
            return Err(format!("{name} 缺少参数括号"));
        }
        let minmax = matches!(name, "min" | "max");
        let list = matches!(name, "sum" | "any" | "all") || minmax && self.peek() == "[";
        if list && !self.take("[") {
            return Err(format!("{name} 需要参数列表"));
        }
        let mut args = vec![self.expression(0, depth)?];
        while self.take(",") {
            args.push(self.expression(0, depth)?);
        }
        if list && !self.take("]") {
            return Err(format!("{name} 参数列表不完整"));
        }
        if minmax && !list && args.len() < 2 {
            return Err(format!("{name} 需要至少两项参数"));
        }
        if name == "abs" && args.len() != 1 {
            return Err("abs 条件只接受一项参数".into());
        }
        if !self.take(")") {
            return Err(format!("{name} 参数括号不完整"));
        }
        Ok(Expr::Function(name.into(), args))
    }

    fn string_arg(&mut self) -> Option<String> {
        let token = self.next()?;
        matches!(token.kind, Kind::Text).then(|| unquote(token.text))
    }
    fn query(&mut self, member: &str) -> Result<Expr, String> {
        if !self.take("(") {
            return Err(format!("{member} 缺少参数括号"));
        }
        if member == "major_maintenance_remaining_hours" {
            self.deps.maintenance = true;
            if self.take(")") {
                return Ok(Expr::Maintenance(None));
            }
            const ERR: &str = "停止时长条件需要比较符和非负有限小时数";
            let cmp = self.string_arg().ok_or(ERR)?;
            let cmp = numeric_comparison(&cmp).ok_or(ERR)?;
            if !self.take(",") {
                return Err(ERR.into());
            }
            let Some(Kind::Number(duration)) = self.next().map(|t| t.kind) else {
                return Err(ERR.into());
            };
            if !self.take(")") {
                return Err(ERR.into());
            }
            return Ok(Expr::Maintenance(Some((cmp, duration))));
        }
        if member == "facility_product_type_count" {
            if !self.take(")") {
                return Err("facility_product_type_count 不接受参数".into());
            }
            self.deps.product = true;
            return Ok(Expr::ProductCount(None));
        }
        let name = self
            .string_arg()
            .filter(|_| self.take(")"))
            .ok_or_else(|| format!("{member} 需要一个字符串参数"))?;
        Ok(match member {
            "inventory_count" => {
                self.deps.inventory = true;
                Expr::Inventory(
                    INVENTORY
                        .iter()
                        .position(|&s| s == name)
                        .ok_or_else(|| format!("不支持的副表仓库资源：{name}"))?,
                )
            }
            "facility_product_count" => {
                self.deps.product = true;
                Expr::ProductCount(Some(
                    product(&name).ok_or_else(|| format!("不支持的产物或订单类型：{name}"))?,
                ))
            }
            "facility_product" => {
                self.deps.product = true;
                if !facility(&name) {
                    return Err(format!("不支持的设施位置：{name}"));
                }
                Expr::Product(room_id(&name).unwrap_or(NONE))
            }
            "facility_has_crafting_plan" => {
                self.deps.crafting = true;
                if name != "factory" {
                    return Err(format!("不支持的加工站位置：{name}"));
                }
                Expr::Boolean(false)
            }
            "facility_has_mastery_plan" | "facility_is_training" | "facility_is_protected" => {
                self.deps.mastery = true;
                if name != "train" {
                    return Err(format!("不支持的训练室位置：{name}"));
                }
                Expr::Boolean(false)
            }
            "group_min_mood" | "group_max_mood" => {
                self.deps.mood = true;
                Expr::GroupMood(name, member == "group_max_mood")
            }
            _ => unreachable!(),
        })
    }
}
