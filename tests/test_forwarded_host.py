import http.client
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from task_console import handler_for, valid_local_host

class ForwardedHostTest(unittest.TestCase):
    def test_host_validation(self):
        for host in ['localhost', 'LOCALHOST:17862', '127.0.0.1:54321', '[::1]:80', '[::1]']:
            self.assertTrue(valid_local_host(host), host)
        for host in [None, '', 'evil.example:7862', 'localhost.evil:7862',
                     'localhost:0', 'localhost:65536', 'localhost:',
                     'user@localhost:80', 'localhost:80/path', '127.0.0.1,evil.example']:
            self.assertFalse(valid_local_host(host), host)

    def test_forwarded_get_and_authenticated_post(self):
        calls = []
        console = SimpleNamespace(title='test', cwd='/tmp', action=lambda data: calls.append(data))
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(console, 7862))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        def request(method, path, host, token=None):
            conn = http.client.HTTPConnection(*server.server_address)
            headers = {'Host': host}
            if token is not None:
                headers['X-Console-Token'] = token
            conn.request(method, path, body='{}' if method == 'POST' else None, headers=headers)
            response = conn.getresponse()
            result = response.status, json.loads(response.read())
            conn.close()
            return result
        try:
            for host in ['localhost:17862', '127.0.0.1:17862', '[::1]:17862']:
                status, client = request('GET', '/api/client', host)
                self.assertEqual(status, 200)
                self.assertEqual(request('POST', '/api/action', host, client['token'])[0], 200)
                self.assertEqual(request('POST', '/api/action', host)[0], 403)
            self.assertEqual(len(calls), 3)
            self.assertEqual(request('GET', '/api/client', 'evil.example:17862')[0], 403)
            self.assertEqual(request('POST', '/api/action', 'evil.example:17862', client['token'])[0], 403)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

if __name__ == '__main__':
    unittest.main()
