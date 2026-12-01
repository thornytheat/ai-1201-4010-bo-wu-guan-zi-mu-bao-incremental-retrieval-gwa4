from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler
import json

from captionshelf.api import ENDPOINT, credentials, server
from captionshelf.domain import RevisionConflict
from tests.runtime_data import CaseData


class TestHttpAndPersistence(CaseData):
    def start(self):
        instance = server(self.desk,credentials({},self.demo),'127.0.0.1',0)
        worker = Thread(target=instance.serve_forever,kwargs={'poll_interval':.02},daemon=True)
        worker.start()
        self.addCleanup(instance.server_close)
        self.addCleanup(worker.join,3)
        self.addCleanup(instance.shutdown)
        return instance

    def request_http(self, service, suffix, body=None, key='field-demo-local'):
        content = None if body is None else json.dumps(body).encode()
        target = Request(f'http://127.0.0.1:{service.server_port}{suffix}',data=content,
                         headers={'Content-Type':'application/json','Authorization':f'Bearer {key}'})
        request = build_opener(ProxyHandler({}))
        try:
            response = request.open(target,timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status,json.load(response)

    def test_live_http_work_and_restrictions(self):
        service = self.start()
        self.assertEqual(self.request_http(service,'/healthz')[1]['cursor'],1)
        self.assertIn(ENDPOINT,self.request_http(service,'/routes')[1]['POST'])
        normal = self.request_http(service,ENDPOINT,self.request)
        self.assertEqual(normal[0],200)
        self.assertEqual(normal[1]['status'],self.demo['expected']['normal'])
        self.assertEqual(self.request_http(service,ENDPOINT,self.request,key='invalid')[0],401)
        self.assertEqual(self.request_http(service,'/publications',self.demo['incident'],key='field-reader-local')[0],403)
        self.assertEqual(self.request_http(service,'/publications',self.demo['incident'])[0],201)
        self.assertEqual(self.request_http(service,'/publications',self.demo['incident'])[0],409)
        degraded = self.request_http(service,ENDPOINT,self.request)
        self.assertEqual(degraded[1]['status'],self.demo['expected']['degraded'])
        self.assertEqual(degraded[1]['cursor'],2)

    def test_cli_history_cannot_be_used_by_reader(self):
        endpoint = self.start()
        bad = self.request | {'at':self.query.at-600}
        reader = self.request_http(endpoint,ENDPOINT,bad,key='field-reader-local')
        self.assertEqual(reader[0],400)
        self.assertIn('only operators',reader[1]['error'])
        self.assertEqual(self.request_http(endpoint,ENDPOINT,bad)[0],200)

    def test_sqlite_allows_only_one_expected_cursor_writer(self):
        with self.desk.store.connect() as connection:
            self.assertEqual(connection.execute('PRAGMA journal_mode').fetchone()[0],'wal')
        with ThreadPoolExecutor(max_workers=2) as running:
            jobs = [running.submit(self.desk.publish,self.demo['incident']) for _ in range(2)]
        results = []
        for future in jobs:
            try:
                results.append(future.result()['cursor'])
            except RevisionConflict:
                results.append('stale')
        self.assertCountEqual(results,[2,'stale'])
        self.assertEqual(len(self.desk.store.timeline()),2)

    def test_checkouts_require_operator_and_report_quota(self):
        from tests.test_screening_handoff import record, screening_request

        cursor = self.desk.store.status()['cursor']
        self.desk.publish({'expected_cursor': cursor, 'effective': 11950, 'patch': {
            'licenses': {'MUS-23-C': 1},
            'changes': [record('zh-one', 'zh-hans', cut='theatrical')]}})
        brief = screening_request(
            [{'language': 'zh-hans', 'accessibility': [], 'cut': 'theatrical'}],
            showtime=20000, screening_id='http-a')
        service = self.start()
        self.assertEqual(self.request_http(service, '/checkouts', key='field-reader-local')[0], 403)
        code, receipt = self.request_http(service, ENDPOINT, brief)
        self.assertEqual(code, 200)
        self.assertEqual(receipt['status'], 'release-screening-handoff')
        second = dict(brief)
        second['context'] = dict(brief['context'], screening_id='http-b')
        self.assertEqual(self.request_http(service, ENDPOINT, second)[0], 409)
        code, overview = self.request_http(service, '/checkouts')
        self.assertEqual(code, 200)
        self.assertEqual(overview['active_by_licence'], {'MUS-23-C': 1})
