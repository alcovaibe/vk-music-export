"""Read complete GitHub Actions collections and require the latest job attempts."""


def collection(api, path, key, limit=20):
    seen = set()
    rows = []
    expected = None
    separator = '&' if '?' in path else '?'
    for page in range(1, limit+1):
        result = api(f'{path}{separator}per_page=100&page={page}')
        total, batch = result['total_count'], result[key]
        if type(total) is not int or total < 0 or not isinstance(batch, list) or len(batch) > 100:
            raise ValueError('Invalid CI collection response')
        if expected is None:
            expected = total
        if total != expected:
            raise ValueError('CI collection changed during pagination')
        for row in batch:
            id = row['id']
            if type(id) is not int or id <= 0 or id in seen:
                raise ValueError('Duplicate or invalid CI collection identity')
            seen.add(id)
            rows.append(row)
        if len(rows) == total:
            return rows
        if len(rows) > total or len(batch) < 100:
            raise ValueError('Incomplete CI collection')
    raise ValueError('CI collection exceeds pagination bound')


def latest_jobs(api, repo, run):
    all_jobs = collection(api, f'repos/{repo}/actions/runs/{run}/jobs?filter=all', 'jobs')
    chosen = {}
    for job in all_jobs:
        name, attempt = job['name'], job['run_attempt']
        if not isinstance(name, str) or not name or type(attempt) is not int or attempt <= 0:
            raise ValueError('Invalid job attempt identity')
        if name in chosen and chosen[name]['run_attempt'] == attempt:
            raise ValueError('Ambiguous repeated job name in one attempt: ' + name)
        if name not in chosen or chosen[name]['run_attempt'] < attempt:
            chosen[name] = job
    for required in ('build', 'interface'):
        if required not in chosen or chosen[required]['conclusion'] != 'success':
            raise ValueError('Latest required job did not succeed: ' + required)
    return sorted(chosen.values(), key=lambda job: job['name'])
