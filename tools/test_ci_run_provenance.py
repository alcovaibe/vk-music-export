import unittest
from ci_run_provenance import collection, latest_jobs


class ProvenanceTest(unittest.TestCase):
    def job(self, id, name, attempt, result='success'):
        return {'id': id, 'name': name, 'run_attempt': attempt, 'conclusion': result}

    def test_paginated_jobs_preserve_latest_attempt_and_older_unrepeated_success(self):
        rows = [self.job(1, 'build', 1), self.job(2, 'interface', 1, 'failure')]
        rows += [self.job(id, 'matrix-'+str(id), 1) for id in range(3, 101)]
        rows.append(self.job(101, 'interface', 2))
        def api(path):
            self.assertIn('filter=all', path)
            page = int(path.split('page=')[-1])
            return {'total_count': len(rows), 'jobs': rows[(page-1)*100:page*100]}
        jobs = latest_jobs(api, 'owner/repo', '123')
        self.assertEqual(len(jobs), 100)
        self.assertEqual(next(j for j in jobs if j['name']=='interface')['run_attempt'], 2)
        rows[-1]['conclusion'] = 'failure'
        with self.assertRaisesRegex(ValueError, 'interface'):
            latest_jobs(api, 'owner/repo', '123')

    def test_missing_or_duplicate_jobs_fail_closed(self):
        for rows in ([self.job(1, 'build', 1)], [self.job(1, 'build', 1), self.job(1, 'interface', 1)],
                     [self.job(1, 'build', 1), self.job(2, 'build', 1), self.job(3, 'interface', 1)]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                latest_jobs(lambda _: {'total_count': len(rows), 'jobs': rows}, 'owner/repo', '123')

    def test_incomplete_or_changed_artifact_collection_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            collection(lambda _: {'total_count': 101, 'artifacts': [{'id': 1}]}, 'artifacts', 'artifacts')
        rows = [{'id': id} for id in range(1,101)]
        def changed(path):
            return {'total_count': 101, 'artifacts': rows} if path.endswith('page=1') else {'total_count': 102, 'artifacts': [{'id': 101}]}
        with self.assertRaisesRegex(ValueError, 'changed'):
            collection(changed, 'artifacts', 'artifacts')
