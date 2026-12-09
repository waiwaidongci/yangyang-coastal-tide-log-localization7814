"""Allot whole volumes to two repositories and rebuild after a flood.

A published edition is one bound volume (册). Each volume carries a set of
tide sessions, identified by station, civil day and slot. Two pages copied
for the same session are still one session, so a duplicate page never
inflates coverage.

Each repository receives exactly two whole volumes. The same volume may be
placed in both repositories (one copy each), which is what makes a flood
survivable. An order maximizes the number of distinct sessions the two
repositories retain together; among placements that reach that maximum it
keeps the largest number of sessions that exist in both repositories. A
placement that retains more of one measure without losing the other always
replaces an inferior one, so the chosen placement is never dominated.

An order is pinned to the publication generation it was planned from.
Late deliveries never enter an existing order: recovery reads that pinned
generation only, keeps the records carried by the surviving repository's
volumes, and withdraws the rest, so a lookup afterwards shows surviving
sessions only.
"""
import itertools
import json

from ..codec import encode
from ..errors import ServiceError
from . import intake, projection

VOLUMES_PER_LIBRARY = 2
MAX_VOLUMES = 32
DEFAULT_LIBRARIES = ('north-library', 'south-library')


def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS holdings_order(
        order_id TEXT PRIMARY KEY,
        generation INTEGER NOT NULL REFERENCES import_commit(generation),
        scope TEXT NOT NULL, libraries TEXT NOT NULL, volumes TEXT NOT NULL,
        coverage TEXT NOT NULL, catalog TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS holdings_recovery(
        order_id TEXT NOT NULL REFERENCES holdings_order(order_id),
        generation INTEGER NOT NULL, order_generation INTEGER NOT NULL,
        flooded TEXT NOT NULL, result TEXT NOT NULL,
        recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(order_id, generation)
    ) WITHOUT ROWID''')


def load(value):
    """Decode a value already stored as JSON text."""
    return json.loads(value)


def session(row):
    """One tide session: a station on one civil day for one slot."""
    return (row['station'], row['day'], row['slot'])


def session_record(value):
    station, day, slot = value
    return {'station': station, 'day': day, 'slot': slot}


def catalog_volumes(db, generation, scope):
    """Group the active records of one generation into whole volumes."""
    volumes = {}
    records = 0
    for row in projection.view(db, generation, scope):
        edition = row['edition']
        if edition is None:
            raise ServiceError(409, 'volume_origin_missing',
                               'An active record has no source volume to allot')
        entry = volumes.setdefault(edition, {'edition': edition, 'active_records': 0,
                                             'sessions': set()})
        entry['active_records'] += 1
        entry['sessions'].add(session(row))
        records += 1
    return volumes, records


def choose_volumes(volumes):
    """Return the best pair of two-volume placements for the two repositories.

    Both repositories may receive the same volume. The scan is exact and
    deterministic: the first placement reaching the best (union, intersection)
    key in ascending volume order wins, so the same catalog always yields the
    same order.
    """
    identifiers = sorted(volumes)
    if len(identifiers) < VOLUMES_PER_LIBRARY:
        raise ServiceError(409, 'insufficient_volumes',
                           'An allotment needs at least two whole volumes')
    if len(identifiers) > MAX_VOLUMES:
        raise ServiceError(422, 'volume_scope_capacity',
                           'Partition the volume catalog before allotting more than 32 volumes')
    sessions = sorted({item for entry in volumes.values() for item in entry['sessions']})
    index = {item: position for position, item in enumerate(sessions)}
    masks = {}
    for identifier in identifiers:
        mask = 0
        for item in volumes[identifier]['sessions']:
            mask |= 1 << index[item]
        masks[identifier] = mask
    options = list(itertools.combinations(identifiers, VOLUMES_PER_LIBRARY))
    likely = [(pair, masks[pair[0]] | masks[pair[1]]) for pair in options]
    # Order: union first (keep the most sessions between the two repositories),
    # then intersection (keep the most sessions that survive one flood), then
    # fewer volumes placed in both copies. The last tie-break can never lower
    # the first two, so a placement that improves one without hurting the other
    # always wins, and a full duplicate is chosen only when it truly helps.
    best_key = (-1, -1, 0)
    best = None
    for left, left_mask in likely:
        for right, right_mask in likely:
            key = ((left_mask | right_mask).bit_count(),
                   (left_mask & right_mask).bit_count(),
                   -len(set(left) & set(right)))
            if key > best_key:
                best_key = key
                best = (left, right)
    if best is None:
        raise ServiceError(409, 'insufficient_volumes', 'An allotment needs two whole volumes')
    return best, sessions


def _library_entry(name, selected, volumes, known_sessions):
    held = set()
    records = 0
    for identifier in selected:
        held |= volumes[identifier]['sessions']
        records += volumes[identifier]['active_records']
    return {'library': name, 'volumes': list(selected),
            'active_records': records,
            'session_count': len(held & known_sessions),
            'sessions': [session_record(item) for item in sorted(held & known_sessions)]}


def issue(db, data):
    order_id = intake.identifier(data.get('order'), 'order')
    scope = intake.identifier(data.get('scope'), 'scope')
    generation = projection.generation(db, data.get('generation'))
    libraries = data.get('libraries', list(DEFAULT_LIBRARIES))
    if not isinstance(libraries, list) or len(libraries) != 2:
        raise ValueError('libraries must contain two repository identifiers')
    libraries = [intake.identifier(name, 'libraries') for name in libraries]
    if len(set(libraries)) != 2:
        raise ValueError('libraries must name two distinct repositories')
    if db.execute('SELECT 1 FROM holdings_order WHERE order_id=?', (order_id,)).fetchone():
        raise ServiceError(409, 'holdings_order_exists',
                           'This allotment order identifier is already in use')
    volumes, records = catalog_volumes(db, generation, scope)
    (left, right), sessions = choose_volumes(volumes)
    known = set(sessions)
    placements = [_library_entry(libraries[0], left, volumes, known),
                  _library_entry(libraries[1], right, volumes, known)]
    left_sessions = set().union(*(volumes[identifier]['sessions'] for identifier in left))
    right_sessions = set().union(*(volumes[identifier]['sessions'] for identifier in right))
    coverage = {'union_sessions': len(left_sessions | right_sessions),
                'intersection_sessions': len(left_sessions & right_sessions),
                'catalog_sessions': len(sessions), 'catalog_records': records,
                'volume_count': len(volumes)}
    catalog = [{'edition': identifier, 'active_records': entry['active_records'],
                'session_count': len(entry['sessions'])}
               for identifier, entry in sorted(volumes.items())]
    stored_volumes = {'libraries': placements,
                      'sessions': {identifier: [session_record(item) for item in sorted(entry['sessions'])]
                                   for identifier, entry in sorted(volumes.items())}}
    db.execute('''INSERT INTO holdings_order(order_id,generation,scope,libraries,volumes,coverage,catalog)
        VALUES(?,?,?,?,?,?,?)''',
               (order_id, generation, scope, encode(libraries), encode(stored_volumes),
                encode(coverage), encode(catalog)))
    return {'order': order_id, 'generation': generation, 'scope': scope,
            'per_library': VOLUMES_PER_LIBRARY, 'libraries': placements,
            'coverage': coverage, 'catalog': catalog, 'recoveries': []}


def _load(db, order_id):
    row = db.execute('SELECT * FROM holdings_order WHERE order_id=?', (order_id,)).fetchone()
    if row is None:
        raise ServiceError(404, 'holdings_order_missing', 'Holdings allotment order was not found')
    return row


def read_order(db, data):
    """Read an order back without taking a write lock or writing audit."""
    row = _load(db, intake.identifier(data.get('order'), 'order'))
    stored = load(row['volumes'])
    recoveries = [load(item['result']) for item in db.execute(
        'SELECT result FROM holdings_recovery WHERE order_id=? ORDER BY generation',
        (row['order_id'],)).fetchall()]
    return {'order': row['order_id'], 'generation': row['generation'], 'scope': row['scope'],
            'per_library': VOLUMES_PER_LIBRARY, 'libraries': stored['libraries'],
            'coverage': load(row['coverage']), 'catalog': load(row['catalog']),
            'recoveries': recoveries}


def _placement(order, library):
    for entry in load(order['volumes'])['libraries']:
        if entry['library'] == library:
            return entry
    raise ServiceError(422, 'library_not_in_order', 'That repository is not on this allotment order')


def _prior_recovery(db, order_id, flooded, head):
    """Return the committed recovery for this flood at the current head, if any.

    Repeated notifications about the same flood must not publish duplicate
    generations; the first committed recovery response is replayed instead.
    """
    for row in db.execute('''SELECT generation,result FROM holdings_recovery
            WHERE order_id=? ORDER BY generation DESC''', (order_id,)).fetchall():
        if row['generation'] == head:
            saved = load(row['result'])
            if saved['flooded_library'] == flooded:
                return saved
    return None


def recover(db, data):
    order_id = intake.identifier(data.get('order'), 'order')
    flooded = intake.identifier(data.get('flooded'), 'flooded')
    previous = projection.ensure_head(db, data)
    order = _load(db, order_id)
    stored = load(order['volumes'])
    names = [entry['library'] for entry in stored['libraries']]
    if flooded not in names:
        raise ServiceError(422, 'library_not_in_order', 'That repository is not on this allotment order')
    prior = _prior_recovery(db, order_id, flooded, previous)
    if prior is not None:
        return dict(prior, created=False)
    survivor = next(name for name in names if name != flooded)
    survivor_entry = _placement(order, survivor)
    preserve = set(survivor_entry['volumes'])
    volume_sessions = stored['sessions']
    missing = sorted(preserve - set(volume_sessions))
    if missing:
        raise ServiceError(409, 'holdings_order_inconsistent',
                           'The allotment order does not record the surviving volumes')
    # Recovery is rebuilt from the generation the order was pinned to, never
    # from later deliveries: a late supplement record never enters the original
    # order. Records published after the order are also withdrawn, so a lookup
    # shows only what the surviving repository's volumes actually hold.
    pinned = projection.generation(db, order['generation'])
    pinned_rows = projection.latest(db, pinned, include_tombstones=True)
    head_rows = projection.latest(db, previous, include_tombstones=True)
    scope = order['scope']
    entities = set()
    for source in (pinned_rows, head_rows):
        entities.update(entity for entity, row in source.items() if row['scope'] == scope)
    held_sessions = set()
    for identifier in preserve:
        for record in volume_sessions[identifier]:
            held_sessions.add((record['station'], record['day'], record['slot']))
    # Keep a record only when the order's pinned copy belongs to a surviving
    # volume and its session is one the surviving volumes actually hold. A
    # later revision or a late delivery never enters the original order, so
    # the pinned payload is what remains on the shelf.
    kept, withdrawn = [], []
    for entity in sorted(entities):
        origin = pinned_rows.get(entity)
        current = head_rows.get(entity)
        if (origin is not None and origin['payload'] is not None
                and origin['scope'] == scope and origin['edition'] in preserve
                and session(load(origin['payload'])) in held_sessions):
            kept.append(origin)
        elif current is not None and current['payload'] is not None:
            withdrawn.append(current)
    number = projection.append(db, None, previous, pinned,
                               f'flood recovery from holdings order {order_id}')
    for row in kept:
        projection.write(db, number, row['entity'], row['revision'], row['payload'],
                         row['edition'], row['evidence_revision'])
    for row in withdrawn:
        projection.write(db, number, row['entity'], row['revision'], None, row['edition'])
    kept_sessions = {session(load(row['payload'])) for row in kept}
    withdrawn_sessions = {session(load(row['payload'])) for row in withdrawn}
    survived = held_sessions & kept_sessions
    lost = withdrawn_sessions - held_sessions
    result = {'order': order_id, 'generation': number, 'recovered_from': pinned,
              'flooded_library': flooded, 'surviving_library': survivor,
              'surviving_volumes': sorted(preserve),
              'kept_records': len(kept), 'withdrawn_records': len(withdrawn),
              'kept_sessions': len(kept_sessions), 'lost_sessions': len(lost),
              'surviving_session_list': [session_record(item) for item in sorted(survived)],
              'lost_session_list': [session_record(item) for item in sorted(lost)],
              'created': True}
    saved = {key: value for key, value in result.items() if key != 'created'}
    db.execute('''INSERT INTO holdings_recovery(order_id,generation,order_generation,flooded,result)
        VALUES(?,?,?,?,?)''', (order_id, number, pinned, flooded, encode(saved)))
    return result