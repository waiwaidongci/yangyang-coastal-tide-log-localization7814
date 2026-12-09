import unittest

from service.domain import semantics


def folio(identity, **changes):
    record = {'scope': 'harbor', 'station': 'old-wharf', 'aliases': ['Côte Ronde'], 'calendar': 'julian',
              'printed_day': '1890-02-02', 'slot': 'am', 'folio': 'Wharf 14 verso'}
    return dict(semantics.clean(record | changes), id=identity)


class TideCivilCalendar(unittest.TestCase):
    def test_julian_and_gregorian_labels_resolve_common_civil_day(self):
        self.assertEqual(semantics.civil('1890-02-02', 'julian'), '1890-02-14')
        self.assertEqual(semantics.civil('1900-02-29', 'julian'), '1900-03-13')
        with self.assertRaises(ValueError):
            semantics.civil('1900-02-29', 'gregorian')

    def test_accents_fold_and_original_printed_day_is_retained(self):
        row = folio('one')
        self.assertEqual(row['printed_day'], '1890-02-02')
        self.assertEqual(row['aliases'], ['cote ronde'])

    def test_unknown_calendar_keeps_two_distinct_date_candidates(self):
        prepared = semantics.query({'scope': 'harbor', 'printed_day': '1890-02-02', 'name': 'Cote Ronde'})
        rows = [folio('one'), folio('two', calendar='gregorian')]
        result = semantics.search(rows, prepared)
        self.assertEqual(result['outcome'], 'calendar_choice_needed')

    def test_collision_keeps_alias_day_and_station_ids(self):
        rows = [folio('one'), folio('two', station='south-wharf')]
        _, anomalies = semantics.diagnose(rows)
        self.assertEqual(anomalies[0]['stations'], ['old-wharf', 'south-wharf'])
        self.assertEqual(anomalies[0]['day'], '1890-02-14')

    def test_am_and_pm_do_not_compete_for_the_same_lookup_cell(self):
        rows = [folio('one'), folio('two', slot='pm', station='south-wharf')]
        self.assertEqual(semantics.diagnose(rows), (2, []))

    def test_unknown_calendar_with_one_valid_interpretation_is_usable(self):
        query = semantics.query({'scope': 'harbor', 'printed_day': '1900-02-29', 'name': 'Côte Ronde'})
        self.assertEqual(query['possible_days'], {'julian': '1900-03-13'})
