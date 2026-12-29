//! Keep one copy of each transaction and completed order. Display can scan
//! timestamps and categories without materializing the JSON report.
use super::{
    orders::{Completed, OrderId},
    resources::KEYS,
    *,
};
use indexmap::IndexMap;
use serde::{Serialize, Serializer, ser::SerializeMap};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub(super) enum Reason {
    Fixed(&'static str),
    Start(Room),
    Collect(Room),
    Order(Room, usize),
}

impl Reason {
    fn label(self) -> String {
        match self {
            Self::Fixed(s) => s.into(),
            Self::Start(r) => format!("manufacture-start:{}", ROOM_IDS[r]),
            Self::Collect(r) => format!("collect-manufacture:{}", ROOM_IDS[r]),
            Self::Order(r, n) => format!("collect-order:{}:{n}", ROOM_IDS[r]),
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub(super) enum Action {
    Transaction(usize),
    Cost(Delta),
    Started(usize),
    Completed(usize),
    Collected(usize),
    Ideal(usize, usize),
    ManufactureDrone(usize),
    TradeDrone(usize),
    UnusedMinutes(f64),
    Recycle(usize),
    Switched(Product, Product),
    Cancelled(Product, Product, f64),
    SwitchDrone(usize),
    Reserved(usize),
    LostMinutes(f64),
}

#[derive(Clone, Copy, Debug)]
struct Event {
    time: f64,
    room: Room,
    action: Action,
}

/// Offsets point into a dense pool of only the fields present in the delta.
/// The resource mask distinguishes absent fields from explicit zeroes.
#[derive(Clone, Copy, Debug)]
pub(super) struct Delta {
    offset: usize,
    mask: u8,
}

#[derive(Clone, Copy, Debug)]
struct Transaction {
    label: usize,
    delta: Delta,
}

#[derive(Default, Debug, Clone)]
pub struct ProductionLog {
    events: Vec<Event>,
    transactions: Vec<Transaction>,
    first_id: usize,
    labels: IndexMap<Reason, String>,
    values: Vec<f64>,
    orders: IndexMap<(Room, usize), Completed>,
    runners: Vec<Vec<String>>,
}

impl ProductionLog {
    pub(super) fn push(&mut self, time: f64, room: Room, action: Action) {
        self.events.push(Event { time, room, action });
    }
    fn store(&mut self, amounts: Amounts) -> Delta {
        let offset = self.values.len();
        self.values.extend(amounts.iter().map(|(_, x)| x));
        Delta {
            offset,
            mask: amounts.mask,
        }
    }
    pub(super) fn transaction(&mut self, time: f64, id: usize, reason: Reason, amounts: Amounts) {
        let i = self.transactions.len();
        if i == 0 {
            self.first_id = id;
        }
        let entry = self.labels.entry(reason);
        let label = entry.index();
        entry.or_insert_with(|| reason.label());
        let delta = self.store(amounts);
        self.transactions.push(Transaction { label, delta });
        self.push(time, NONE, Action::Transaction(i));
    }
    pub(super) fn cost(&mut self, time: f64, room: Room, amounts: Amounts) {
        let delta = self.store(amounts);
        self.push(time, room, Action::Cost(delta));
    }
    pub(super) fn order(&mut self, time: f64, room: Room, done: Completed, collected: bool) {
        let key = (room, done.base.number);
        let entry = self.orders.entry(key);
        let i = entry.index();
        entry.or_insert(done);
        self.push(
            time,
            room,
            if collected {
                Action::Collected(i)
            } else {
                Action::Completed(i)
            },
        );
    }
    pub(super) fn ideal<'a>(
        &mut self,
        time: f64,
        room: Room,
        number: usize,
        ids: impl Iterator<Item = &'a str> + Clone,
    ) {
        let group = self
            .runners
            .iter()
            .position(|v| v.iter().map(String::as_str).eq(ids.clone()))
            .unwrap_or_else(|| {
                self.runners.push(ids.map(str::to_owned).collect());
                self.runners.len() - 1
            });
        self.push(time, room, Action::Ideal(number, group));
    }
    pub fn len(&self) -> usize {
        self.events.len()
    }
    pub fn is_empty(&self) -> bool {
        self.events.is_empty()
    }
    pub fn transaction_count(&self) -> usize {
        self.transactions.len()
    }
    pub fn time(&self, i: usize) -> f64 {
        self.events[i].time
    }
    pub fn room(&self, i: usize) -> Option<&'static str> {
        ROOM_IDS.get(self.events[i].room).copied()
    }
    fn label(&self, i: usize) -> &str {
        &self.labels[self.transactions[i].label]
    }
    pub fn kind(&self, i: usize) -> &str {
        match self.events[i].action {
            Action::Transaction(t) => self.label(t),
            Action::Cost(_) => "manufacture-cost",
            Action::Started(_) => "order-started",
            Action::Completed(_) => "order-completed",
            Action::Collected(_) => "order-collected",
            Action::Ideal(..) => "run-order-ideal",
            Action::ManufactureDrone(_) => "native-manufacture-drone",
            Action::TradeDrone(_) => "native-trade-drone",
            Action::UnusedMinutes(_) => "unused-drone-base-minutes",
            Action::Recycle(_) => "recycle-collected",
            Action::Switched(..) => "product-switched",
            Action::Cancelled(..) => "product-switch-cancelled-work",
            Action::SwitchDrone(_) => "product-switch-drone",
            Action::Reserved(_) => "generated-switch-reserved",
            Action::LostMinutes(_) => "product-switch-drone-loss",
        }
    }

    pub fn event(&self, i: usize) -> Value {
        json!(EventView(self, i))
    }
    pub(crate) fn events_packed(&self) -> impl Serialize + '_ {
        Rows((0..self.len()).map(|i| PackedEvent(self, i)))
    }
    pub(crate) fn transaction_range(&self) -> [usize; 2] {
        [self.first_id, self.transactions.len()]
    }
    pub(crate) fn transaction_labels(&self) -> impl Serialize + '_ {
        Rows(self.labels.values())
    }
    pub fn events(&self) -> impl Serialize + '_ {
        Rows((0..self.len()).map(|i| EventView(self, i)))
    }
    pub fn entries(&self) -> impl Serialize + '_ {
        Rows((0..self.transaction_count()).map(|i| LedgerEntry {
            reason: self.reason(i),
            delta: DeltaView(self, self.transactions[i].delta),
        }))
    }
    fn reason(&self, i: usize) -> ReasonId<'_> {
        ReasonId(self.first_id + i, self.label(i))
    }
    pub fn applied_reasons(&self) -> impl Serialize + '_ {
        Rows((0..self.transaction_count()).map(|i| self.reason(i)))
    }
    pub fn attach(self, production: &mut Value) {
        self.expand(production);
    }
    pub(super) fn expand(&self, production: &mut Value) {
        production["events"] = json!(self.events());
        production["ledger"]["entries"] = json!(self.entries());
        production["ledger"]["appliedReasons"] = json!(self.applied_reasons());
    }
}

struct Rows<I>(I);
impl<I: Iterator + Clone> Serialize for Rows<I>
where
    I::Item: Serialize,
{
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.collect_seq(self.0.clone())
    }
}

#[derive(Serialize)]
struct LedgerEntry<'a> {
    reason: ReasonId<'a>,
    delta: DeltaView<'a>,
}
struct ReasonId<'a>(usize, &'a str);
impl Serialize for ReasonId<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.collect_str(&format_args!("{}:{}", self.0, self.1))
    }
}
struct DeltaView<'a>(&'a ProductionLog, Delta);
impl Serialize for DeltaView<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut bits = self.1.mask;
        let mut pos = self.1.offset;
        let mut map = serializer.serialize_map(Some(bits.count_ones() as usize))?;
        while bits != 0 {
            map.serialize_entry(KEYS[bits.trailing_zeros() as usize], &self.0.values[pos])?;
            bits &= bits - 1;
            pos += 1;
        }
        map.end()
    }
}

// Each committed transaction pushes one event in journal order. Its label
// and exact delta reconstruct the ledger row, including the post-warmup id.
struct PackedEvent<'a>(&'a ProductionLog, usize);
impl Serialize for PackedEvent<'_> {
    fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> {
        let Self(log, i) = *self;
        let event = log.events[i];
        if let Action::Transaction(t) = event.action {
            let txn = log.transactions[t];
            (event.time, txn.label, DeltaView(log, txn.delta)).serialize(s)
        } else {
            EventView(log, i).serialize(s)
        }
    }
}
struct EventView<'a>(&'a ProductionLog, usize);
impl Serialize for EventView<'_> {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        use Action::*;
        let Self(log, i) = *self;
        let Event { time, room, action } = log.events[i];
        let kind = log.kind(i);
        let fields = match action {
            Transaction(_) => 3,
            Ideal(..) | Completed(_) | Collected(_) | Switched(..) => 5,
            Cancelled(..) => 6,
            _ => 4,
        };
        let mut m = serializer.serialize_map(Some(fields))?;
        match action {
            Transaction(t) => {
                m.serialize_entry("time", &time)?;
                m.serialize_entry("type", kind)?;
                m.serialize_entry("delta", &DeltaView(log, log.transactions[t].delta))?;
            }
            Cost(delta) => {
                m.serialize_entry("time", &time)?;
                m.serialize_entry("type", kind)?;
                m.serialize_entry("roomId", ROOM_IDS[room])?;
                m.serialize_entry("delta", &DeltaView(log, delta))?;
            }
            Started(_) | Completed(_) | Collected(_) => {
                m.serialize_entry("type", kind)?;
                m.serialize_entry("roomId", ROOM_IDS[room])?;
                match action {
                    Started(n) => m.serialize_entry("orderId", &OrderId(room, n))?,
                    Completed(j) | Collected(j) => {
                        let done = log.orders[j];
                        m.serialize_entry("orderId", &OrderId(room, done.base.number))?;
                        m.serialize_entry("order", &done.view(room))?;
                    }
                    _ => unreachable!(),
                }
                m.serialize_entry("time", &time)?;
            }
            UnusedMinutes(_) | ManufactureDrone(_) | TradeDrone(_) | Recycle(_) => {
                m.serialize_entry("type", kind)?;
                m.serialize_entry("roomId", ROOM_IDS[room])?;
                match action {
                    UnusedMinutes(n) => m.serialize_entry("amount", &n)?,
                    ManufactureDrone(n) => m.serialize_entry("amount", &n)?,
                    _ => {}
                }
                m.serialize_entry("time", &time)?;
                if let TradeDrone(n) | Recycle(n) = action {
                    m.serialize_entry("amount", &n)?;
                }
            }
            _ => {
                m.serialize_entry("type", kind)?;
                m.serialize_entry("time", &time)?;
                m.serialize_entry("roomId", ROOM_IDS[room])?;
                match action {
                    Switched(old, new) | Cancelled(old, new, _) => {
                        if let Cancelled(_, _, amount) = action {
                            m.serialize_entry("amount", &amount)?;
                        }
                        m.serialize_entry("fromProduct", old.raw())?;
                        m.serialize_entry("toProduct", new.raw())?;
                    }
                    Ideal(n, group) => {
                        m.serialize_entry("orderId", &OrderId(room, n))?;
                        m.serialize_entry("operatorIds", &log.runners[group])?;
                    }
                    SwitchDrone(n) | Reserved(n) => m.serialize_entry("amount", &n)?,
                    LostMinutes(x) => m.serialize_entry("amount", &x)?,
                    _ => unreachable!(),
                }
            }
        }
        m.end()
    }
}
