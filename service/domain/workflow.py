"""Expose publication, integrity checking, contextual reading-room, and holdings actions."""
from . import holdings, intake, locator, projection, semantics, verify


def configure(db):
    intake.setup(db)
    projection.setup(db)
    verify.setup(db)
    locator.setup(db)
    holdings.setup(db)


ACTIONS = {
    'stage-tide-ledger': intake.stage,
    'publish-tide-catalog': projection.project,
    'locate-tide-observation': locator.search,
    'check-station-alias-cells': verify.run,
    'record-tide-observation-lookup': locator.keep,
    'show-civil-date-conversions': semantics.calendar_preview,
    'show-station-sessions': semantics.slot_inventory,
    'source-rejections': intake.rejection_report,
    'read-source-line': intake.line_at,
    'delivery-manifest': intake.manifest,
    'restore-publication': projection.restore,
    'publication-omissions': projection.omissions,
    'source-history': projection.timeline,
    'publication-coverage': projection.coverage_by_edition,
    'browse-source-scope': locator.browse,
    'read-reading-trace': locator.trace_details,
    'replay-reading-trace': locator.replay,
    'review-reading-trace': locator.review,
    'compare-lookup-window': locator.lookup_window,
    'open-reading-traces': locator.open_traces,
    'read-integrity-report': verify.inspect,
    'compare-integrity-reports': verify.compare,
    'list-integrity-reports': verify.listings,
    'open-repair-case': verify.open_case,
    'resolve-repair-case': verify.finish_case,
    'track-recurring-findings': verify.recurring_issues,
    'issue-holdings-allotment': holdings.issue,
    'recover-holdings-allotment': holdings.recover,
    'read-holdings-allotment': holdings.read_order,
}

REPLAY_ACTIONS = set()

# Actions that only read committed state. They run without a write transaction,
# so concurrent read-backs of one allotment order do not contend on the write
# lock and leave no audit rows.
READ_ONLY_ACTIONS = {
    'locate-tide-observation',
    'show-civil-date-conversions',
    'show-station-sessions',
    'source-rejections',
    'read-source-line',
    'delivery-manifest',
    'publication-omissions',
    'source-history',
    'publication-coverage',
    'browse-source-scope',
    'read-reading-trace',
    'replay-reading-trace',
    'compare-lookup-window',
    'open-reading-traces',
    'read-integrity-report',
    'compare-integrity-reports',
    'list-integrity-reports',
    'track-recurring-findings',
    'read-holdings-allotment',
}
