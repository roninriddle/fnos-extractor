"""Directory grants and user ACLs from the local fnOS Open API."""

import http.client
import json
import os
import re
import socket
import uuid
from functools import cached_property
from pathlib import Path


class AccessUnavailable(RuntimeError):
    pass


class GatewayConnection(http.client.HTTPConnection):
    def connect(self):
        with_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with_socket.settimeout(self.timeout)
            with_socket.connect('/var/run/trim_open_gateway_apiscope.socket')
        except OSError:
            with_socket.close()
            raise
        self.sock = with_socket


class FnosAccess:
    def __init__(self, uid):
        self.uid = uid
        self.permissions = {}

    def _call(self, method, data):
        token = os.environ.get('TRIM_API_TOKEN')
        if not token:
            raise AccessUnavailable('飞牛目录授权服务未就绪')
        conn = GatewayConnection('localhost', timeout=4)
        try:
            conn.request('POST', '/api/v1/trimapp', json.dumps({
                'reqId': uuid.uuid4().hex,
                'req': method,
                'appName': 'fnos-extractor',
                'data': data,
            }), {'Content-Type': 'application/json', 'Authorization': f'Bearer {token}'})
            response = conn.getresponse()
            result = json.load(response)
            if response.status != 200 or not isinstance(result, dict) or result.get('code') != 0:
                raise AccessUnavailable('飞牛未能确认目录授权')
            return result.get('data')
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise AccessUnavailable('无法查询飞牛目录授权') from exc
        finally:
            conn.close()

    @cached_property
    def roots(self):
        data = self._call('trim.file.getSharedAccessibleFolders', {})
        if not isinstance(data, dict) or not isinstance(data.get('paths'), list):
            raise AccessUnavailable('飞牛返回的授权目录列表无效')
        roots = []
        for value in data['paths']:
            if not isinstance(value, str) or not re.fullmatch(r'/vol[0-9]+/.+', value.rstrip('/')):
                continue
            path = Path(value)
            try:
                if path.resolve(strict=True) == path and path.is_dir():
                    roots.append(path)
            except (OSError, RuntimeError):
                continue
        return tuple(dict.fromkeys(roots))

    def allowed(self, paths, permission):
        pending = list(dict.fromkeys(path for path in paths if path not in self.permissions))
        for start in range(0, len(pending), 128):
            batch = pending[start:start + 128]
            data = self._call('trim.file.checkUserACL', {'uid': self.uid, 'path': batch})
            if not isinstance(data, list):
                raise AccessUnavailable('飞牛返回的目录权限无效')
            found = {item.get('path'): item for item in data if isinstance(item, dict)}
            for path in batch:
                self.permissions[path] = found.get(path, {})
        return {path for path in paths if self.permissions[path].get(permission) is True}
