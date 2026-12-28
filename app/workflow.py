"""Phase 2E vocabulary and conservative translation of legacy states."""
STATUSES = (
    'Receipt (lab intake)', 'preservation', 'brute force', 'awaiting support',
    'acquisition', 'acquisition failed', 'awaiting examination',
    'examination in progress', 'examination complete', 'report in progress',
    'awaiting QA', 'QA corrections required', 'Completed', 'unable to process',
    'cancelled',
)
LEGACY = {status.casefold(): status for status in STATUSES}
LEGACY.update({
    'awaiting processing': STATUSES[0],
    'awaiting unlock': STATUSES[2],
    'unlock in progress': STATUSES[2],
    'awaiting acquisition': STATUSES[4],
    'acquisition in progress': STATUSES[4],
})

def current_status(value):
    # Retain pickup, hold and unknown legacy states until a user records a new state.
    return LEGACY.get(value.casefold(), value)


# Display-only status tones. Unknown legacy labels remain visible and neutral.
STATUS_TONES = {
    'active':'teal', 'in lab':'teal', 'recorded location':'teal', 'preservation':'teal',
    'completed':'green', 'closed':'green', 'returned':'green', 'released':'green',
    'approved':'green', 'examination complete':'green',
    'on hold':'amber', 'awaiting support':'amber', 'awaiting examination':'amber',
    'ready for notice':'amber', 'missing intake':'amber', 'location unconfirmed':'amber',
    'current location not confirmed':'amber', 'unconfirmed':'amber',
    'awaiting pickup':'blue', 'receipt (lab intake)':'blue', 'acquisition':'blue',
    'examination in progress':'blue', 'report in progress':'blue', 'off-site transfer':'blue',
    'outside laboratory':'blue', 'draft':'blue', 'finalized':'blue', 'brute force':'blue',
    'awaiting qa':'red', 'qa corrections required':'red', 'corrections required':'red',
    'acquisition failed':'red', 'overdue':'red', 'unable to process':'red',
    'cancelled':'neutral', 'retired':'neutral', 'digital only':'neutral',
    'not required':'neutral', 'superseded':'neutral'
}

def status_badge(value):
    from markupsafe import Markup
    text = str(value or '—')
    tone = STATUS_TONES.get(current_status(text).casefold(), 'neutral')
    classes = 'status-badge status-' + tone
    if tone == 'red':
        classes += ' urgent-state'
    return Markup('<span class="{}">{}</span>').format(classes, text)


def statistics_status_rows(rows):
    """Use sentence case while retaining acronyms and stored workflow values."""
    return [(label[:1].upper() + label[1:] if label else label, count)
            for label, count in rows]
