"""Locate coastal observing entries by normalized name and explicit civil calendars."""
from collections import defaultdict
from datetime import date
import re
import unicodedata

INVARIANT = 'station_pair_conflicts_per_civil_day'
CALENDARS = ('gregorian', 'julian')
DATE = re.compile(r'([0-9]{4})-([0-9]{2})-([0-9]{2})\Z')


def name(value):
    from .intake import text
    value = unicodedata.normalize('NFKD', text(value, 'coastal station name', 65).casefold())
    stripped = ''.join(ch for ch in value if not unicodedata.combining(ch))
    result = ' '.join(re.findall(r'[^\W_]+', stripped))
    if not result:
        raise ValueError('station name must include letters')
    return result


def civil(value, calendar):
    if not isinstance(value, str) or (match := DATE.fullmatch(value)) is None:
        raise ValueError('observation date must be YYYY-MM-DD')
    year, month, day = map(int, match.groups())
    if not 1500 <= year <= 2099 or not 1 <= month <= 12:
        raise ValueError('observation outside supported archival window')
    if calendar == 'gregorian':
        return date(year, month, day).isoformat()
    if calendar != 'julian':
        raise ValueError('calendar must be gregorian or julian')
    lengths = (31, 29 if year % 4 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    if not 1 <= day <= lengths[month - 1]:
        raise ValueError('invalid julian calendar day')
    adjust = (14 - month) // 12
    moved_year = year + 4800 - adjust
    moved_month = month + 12 * adjust - 3
    jdn = day + (153 * moved_month + 2) // 5 + 365 * moved_year + moved_year // 4 - 32083
    return date.fromordinal(jdn - 1721425).isoformat()


def scope(data):
    return data['scope']


def clean(data):
    from .intake import identifier, text
    route = identifier(data.get('scope'), 'coastal district')
    station = identifier(data.get('station'), 'station')
    encoding = data.get('calendar')
    original = data.get('printed_day')
    observed = civil(original, encoding)
    aliases = data.get('aliases')
    if not isinstance(aliases, list) or not 1 <= len(aliases) <= 12:
        raise ValueError('provide 1–12 names from the station register')
    moment = data.get('slot')
    if moment not in ('am', 'pm'):
        raise ValueError('slot must be am or pm')
    return {'scope': route, 'station': station, 'aliases': sorted({name(a) for a in aliases}),
            'day': observed, 'printed_day': original, 'calendar': encoding, 'slot': moment,
            'folio': text(data.get('folio'), 'folio')}


def query(data):
    from .intake import identifier
    mode = data.get('calendar')
    if mode is not None and mode not in CALENDARS:
        raise ValueError('calendar must be gregorian or julian')
    possible = {}
    for calendar in (CALENDARS if mode is None else (mode,)):
        try:
            possible[calendar] = civil(data.get('printed_day'), calendar)
        except ValueError:
            if mode is not None:
                raise
    if not possible:
        raise ValueError('no usable civil date interpretation')
    slot = data.get('slot')
    if slot not in (None, 'am', 'pm'):
        raise ValueError('slot must be am or pm')
    station = data.get('station')
    return {'scope': identifier(data.get('scope'), 'coastal district'), 'alias': name(data.get('name')),
            'possible_days': possible, 'slot': slot, 'station': identifier(station, 'station') if station is not None else None}


def search(rows, query):
    matching = []
    for row in rows:
        if query['alias'] not in row['aliases'] or (query['slot'] is not None and query['slot'] != row['slot']):
            continue
        applied = sorted(origin for origin, canonical in query['possible_days'].items() if canonical == row['day'])
        if applied and (not query['station'] or query['station'] == row['station']):
            matching.append(dict(row, interpretations=applied))
    stations = {row['station'] for row in matching}
    dates = {row['day'] for row in matching}
    contents = {(row['station'], row['day'], row['slot'], row['folio']) for row in matching}
    if not matching:
        outcome = 'no_observation_at_civil_date'
    elif len(dates) > 1:
        outcome = 'calendar_choice_needed'
    elif len(stations) > 1:
        outcome = 'alias_names_multiple_stations'
    elif len(contents) > 1:
        outcome = 'observation_slot_or_folio_needed'
    else:
        outcome = 'observation_located'
    return {'outcome': outcome, 'matches': matching, 'calendar_choices': query['possible_days'], 'alias': query['alias']}


def conflict_pairs(rows):
    """Distinct conflicting station pairs per civil day and slot.

    Two stations conflict when they share one normalized alias in the same
    civil day and slot. The same physical pair can be exposed by several
    aliases or several folio rows, but it is still one pair to inspect, so
    it is reported once per day and slot. Same-station folio duplicates are
    not station pairs and are handled as evidence findings.
    """
    cells = defaultdict(list)
    for row in rows:
        for alias in row['aliases']:
            cells[(alias, row['day'], row['slot'])].append(row)
    pairs = defaultdict(lambda: {'aliases': set(), 'folios': set(), 'ids': set()})
    for (alias, day, slot), items in cells.items():
        stations = {row['station'] for row in items}
        if len(stations) <= 1:
            continue
        ordered = sorted(stations)
        for left in range(len(ordered)):
            for right in range(left + 1, len(ordered)):
                record = pairs[(day, slot, ordered[left], ordered[right])]
                record['aliases'].add(alias)
                record['folios'].update((row['station'], row['folio']) for row in items
                                        if row['station'] in (ordered[left], ordered[right]))
                record['ids'].update(row['id'] for row in items
                                     if row['station'] in (ordered[left], ordered[right]))
    return cells, pairs


def diagnose(rows):
    cells, pairs = conflict_pairs(rows)
    findings = []
    for (day, slot, left, right), record in sorted(pairs.items()):
        findings.append({
            'location': f'{day}/{slot}/{left}/{right}', 'day': day, 'slot': slot,
            'stations': [left, right], 'aliases': sorted(record['aliases']),
            'folios': sorted(folio for _, folio in record['folios']),
            'ids': sorted(record['ids']),
            'suspected_cause': 'homonymous_stations_or_bad_merge'})
    # Same-station folio duplicates remain evidence-quality findings but are
    # never counted as conflicting station pairs.
    for (alias, day, slot), items in sorted(cells.items()):
        folios = {(row['station'], row['folio']) for row in items}
        if len(folios) > 1 and len({station for station, _ in folios}) == 1:
            findings.append({'location': f'{alias}/{day}/{slot}', 'alias': alias, 'day': day,
                             'slot': slot, 'stations': sorted({station for station, _ in folios}),
                             'folios': sorted({folio for _, folio in folios}),
                             'ids': sorted(item['id'] for item in items),
                             'suspected_cause': 'folio_duplicate_on_calendar_conversion'})
    return len(cells), findings


def calendar_preview(db, data):
    conditions = query(data)
    return {'scope': conditions['scope'], 'alias': conditions['alias'], 'canonical_dates': conditions['possible_days']}


def slot_inventory(db, data):
    from .projection import generation, view
    criteria = query(data)
    version = generation(db, data.get('generation'))
    available = defaultdict(set)
    for row in view(db, version, criteria['scope']):
        if criteria['alias'] in row['aliases'] and row['day'] in criteria['possible_days'].values():
            available[row['day'], row['slot']].add(row['station'])
    return {'generation': version, 'alias': criteria['alias'], 'sessions': [
        {'day': day, 'slot': slot, 'stations': sorted(stations)} for (day, slot), stations in sorted(available.items())]}
