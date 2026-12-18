"""Privacy-safe, versioned inspection results shared by terminal and JSON commands."""

DECISION_EXIT = {'passed': 0, 'held': 1, 'incomplete': 2}
_REASONS = {
    'private': 'private_word', 'credential': 'credential', 'code': 'code_file', 'credit': 'credit_line',
    'destination': 'destination_unapproved', 'file': 'file_unapproved', 'rewrite': 'rewrite',
    'LFS': 'lfs_transfer', 'transfer': 'transfer_unapproved', 'hook': 'hook_failed', 'error': 'inspection_incomplete',
}
_FINDINGS = (('private', 'private_word'), ('credentials', 'credential'), ('code', 'code_file'),
             ('credits', 'credit_line'))


def reason(kind):
    return _REASONS.get(kind, kind)


def exit_code(record):
    return DECISION_EXIT[record['decision']]


def inspection(source, reading=None, *, policy_mode='default', word_list_available=False, reasons=(), complete=True,
               receiver_listing='not_used'):
    reading = reading or {}
    codes = {reason(value) for value in reasons}
    findings = {}
    for field, code in _FINDINGS:
        count = reading.get('finding_counts', {}).get(code, len(reading.get(field, ())))
        findings[code] = count
        if count:
            codes.add(code)
    decision = 'incomplete' if not complete else 'held' if codes else 'passed'
    result = dict(version=1, source=source, decision=decision, reasons=sorted(codes), complete=complete,
                  policy_mode=policy_mode, word_list_available=word_list_available,
                  commits=reading.get('commits', 0), added_lines=reading.get('lines', 0),
                  new_paths=reading.get('files', 0), opaque_files=len(reading.get('opaque', ())),
                  approved_files=reading.get('approved_files', 0), findings=findings,
                  receiver_listing=receiver_listing)
    if 'ref_updates' in reading:
        result['ref_updates'] = reading['ref_updates']
    if reading.get('finding_truncated'):
        result['finding_truncated'] = sorted(reason(value) for value in reading['finding_truncated'])
    return result


def incomplete(source, code='inspection_incomplete', **kwargs):
    return inspection(source, reasons=(code,), complete=False, **kwargs)


def from_receipt(record):
    """Project the additive Git receipt v1 fields without its time or masked destination label."""
    reasons = {reason(value) for value in record.get('reasons', ())}
    complete = bool(record.get('inspected')) and 'inspection_incomplete' not in reasons
    reading = dict(commits=record.get('commits', 0), lines=record.get('added_lines', 0),
                   files=record.get('new_names', 0), opaque=[None] * record.get('name_only', 0),
                   approved_files=record.get('approved_files', 0), ref_updates=record.get('ref_updates', 0),
                   finding_truncated=record.get('finding_truncated', ()))
    result = inspection(record.get('source', 'preview'), reading,
                        policy_mode=record.get('policy', 'unread'),
                        word_list_available=record.get('word_list_loaded', False), reasons=reasons,
                        complete=complete, receiver_listing=record.get('receiver_listing', 'not_used'))
    for code, count in record.get('finding_counts', {}).items():
        result['findings'][code] = count
    return result


def combine(source, inspections):
    inspections = list(inspections)
    if not inspections:
        return incomplete(source)
    order = {'passed': 0, 'held': 1, 'incomplete': 2}
    decision = max((item['decision'] for item in inspections), key=order.get)
    modes = {item['policy_mode'] for item in inspections}
    result = dict(version=1, source=source, decision=decision,
                  reasons=sorted(set().union(*(set(item['reasons']) for item in inspections))),
                  complete=all(item['complete'] for item in inspections),
                  policy_mode=modes.pop() if len(modes) == 1 else 'mixed',
                  word_list_available=all(item['word_list_available'] for item in inspections),
                  commits=sum(item['commits'] for item in inspections),
                  added_lines=sum(item['added_lines'] for item in inspections),
                  new_paths=sum(item['new_paths'] for item in inspections),
                  opaque_files=sum(item['opaque_files'] for item in inspections),
                  approved_files=sum(item['approved_files'] for item in inspections),
                  findings={code: sum(item['findings'][code] for item in inspections) for _, code in _FINDINGS},
                  receiver_listing=('verified' if all(item['receiver_listing'] == 'verified' for item in inspections)
                                    else 'fallback' if any(item['receiver_listing'] == 'fallback' for item in inspections)
                                    else 'not_used'),
                  destinations=inspections)
    if any('ref_updates' in item for item in inspections):
        result['ref_updates'] = sum(item.get('ref_updates', 0) for item in inspections)
    truncated = sorted(set().union(*(set(item.get('finding_truncated', ())) for item in inspections)))
    if truncated:
        result['finding_truncated'] = truncated
    return result


def status(repositories, *, operational=False):
    repositories = list(repositories)
    reasons = sorted(set().union(*(set(item['reasons']) for item in repositories))) if repositories else []
    if operational:
        decision = 'incomplete'
    elif any(item['decision'] != 'passed' for item in repositories) or not repositories:
        decision = 'held'
    else:
        decision = 'passed'
    return dict(version=1, source='status', decision=decision, reasons=reasons,
                complete=not operational, repositories=repositories)


def status_repository(*, reasons=(), complete=True, policy_mode='default', word_list_available=False,
                      hook_health=None, destinations=(), approved_files=0):
    reasons = sorted(set(reasons))
    decision = 'incomplete' if not complete else 'held' if reasons else 'passed'
    return dict(decision=decision, reasons=reasons, complete=complete, policy_mode=policy_mode,
                word_list_available=word_list_available, hook_health=hook_health or {},
                destinations=list(destinations), approved_files=approved_files)
