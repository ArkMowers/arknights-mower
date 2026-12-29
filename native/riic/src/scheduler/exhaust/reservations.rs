//! A dynamic exhaustion deadline is valid only for the same occupational
//! rules and products. Physical observations never invalidate it.
use super::*;
use indexmap::IndexMap;

#[derive(Clone, Debug, PartialEq)]
struct Role {
    name: Op,
    home: Slot,
    group: Group,
    replacements: Vec<Op>,
    exhaust: bool,
    workaholic: bool,
    full: bool,
    lower: f64,
    upper: f64,
    room: Option<(Kind, Product)>,
}

#[derive(Default, Clone, Debug)]
pub struct Signatures(IndexMap<usize, Vec<Role>>);

fn signature(d: &Data, t: &Task) -> Option<Vec<Role>> {
    if t.kind != T::Exhaust || t.request.is_some() || !t.plan.is_empty() || t.retains() {
        return None;
    }
    let mut names: OpSet = t
        .metadata
        .split(',')
        .filter_map(|name| d.game().resolve(name))
        .collect();
    for id in names.ids() {
        if d.group(id) != 0 {
            names.extend(d.members(d.group(id)));
        }
    }
    Some(
        names
            .ids()
            .map(|name| {
                let spec = d.spec(name);
                let r = room(spec.home);
                Role {
                    name,
                    home: spec.home,
                    group: d.group(name),
                    replacements: d.replacements(name).to_vec(),
                    exhaust: spec.exhaust,
                    workaholic: spec.workaholic,
                    full: spec.rest_full,
                    lower: spec.lower,
                    upper: spec.upper,
                    room: (r != NONE).then(|| (d.plan.layout.kinds[r], d.rules.products[r])),
                }
            })
            .collect(),
    )
}

pub fn signatures(d: &Data, tasks: &[Task]) -> Signatures {
    Signatures(
        tasks
            .iter()
            .filter_map(|t| Some((t.id, signature(d, t)?)))
            .collect(),
    )
}

pub fn invalidate(d: &Data, q: &mut Vec<Task>, previous: &Signatures) {
    if !previous.0.is_empty() {
        q.retain(|t| {
            previous
                .0
                .get(&t.id)
                .is_none_or(|before| signature(d, t).is_none_or(|after| &after == before))
        });
    }
}

pub fn pending<'a>(d: &Data, tasks: &'a [Task], id: Op) -> Option<&'a Task> {
    tasks.iter().find(|t| {
        t.kind == T::Exhaust
            && t.metadata
                .split(',')
                .any(|name| d.game().resolve(name) == Some(id))
    })
}
