# -*- coding: utf-8 -*-
"""T5 独立验收用 HTTP 辅助（只通过公开接口与测试夹具，不调用业务内部函数）。

用于：
- tests/v4/acceptance/test_acceptance_*.py（标准 unittest 验收）；
- .aoas-dev/acceptance/ 浏览器验收编排脚本（先通过真实 HTTP 导入链路写入合成夹具）。

所有数据均来自 tests/v4/fixtures 合成夹具，不访问真实业务目录。
"""
from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

HERE = Path(__file__).resolve().parent
TESTS_V4 = HERE.parent
REPO_ROOT = TESTS_V4.parents[1]
for p in (str(TESTS_V4), str(REPO_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from conftest import http_request, multipart_body  # noqa: E402

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
DEFAULT_FIELDS: Dict[str, str] = {
    "store": "DEMO",
    "market": "US",
    "currency": "USD",
    "tz": "Asia/Shanghai",
    "attribution": "7d",
}


class AcceptanceError(AssertionError):
    pass


def api(port: int, token: str, method: str, path: str, *, body: Any = None, headers: Optional[Dict[str, str]] = None,
        timeout: float = 15.0):
    return http_request(port, method, path, token=token, body=body, headers=headers, timeout=timeout)


def wait_job(port: int, token: str, job_id: str, timeout: float = 25.0) -> Dict[str, Any]:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        resp = api(port, token, "GET", f"/api/v1/jobs/{job_id}")
        if resp.status != 200:
            raise AcceptanceError(f"任务状态获取失败: {resp.status} {resp.text[:300]}")
        last = resp.json()
        if last.get("state") in ("ready", "failed", "cancelled"):
            return last
        time.sleep(0.02)
    raise AcceptanceError(f"任务超时未结束: {last}")


def upload_preview(port: int, token: str, filename: str, data: bytes, *, kind: Optional[str] = None,
                   fields: Optional[Dict[str, Optional[str]]] = None):
    """POST /api/v1/imports/preview（multipart）；返回 (payload, job)。"""
    form = dict(DEFAULT_FIELDS)
    if kind is not None:
        form["kind"] = kind
    if kind == "sif":
        form.setdefault("product", "DEMO01")
    for k, v in (fields or {}).items():
        if v is None:
            form.pop(k, None)
        else:
            form[k] = str(v)
    body, ctype = multipart_body(
        fields={k: str(v) for k, v in form.items()},
        files={"file": (filename, data, XLSX_MIME)},
    )
    resp = api(port, token, "POST", "/api/v1/imports/preview", body=body, headers={"Content-Type": ctype}, timeout=20.0)
    if resp.status != 202:
        raise AcceptanceError(f"preview 上传失败 {filename}: {resp.status} {resp.text[:400]}")
    payload = resp.json()
    job = wait_job(port, token, payload["job_id"])
    return payload, job


def preview_ready(port: int, token: str, filename: str, data: bytes, *, kind: Optional[str] = None,
                  fields: Optional[Dict[str, Optional[str]]] = None) -> Dict[str, Any]:
    payload, job = upload_preview(port, token, filename, data, kind=kind, fields=fields)
    if job.get("state") != "ready":
        raise AcceptanceError(f"preview 任务失败 {filename}: {job}")
    resp = api(port, token, "GET", f"/api/v1/previews/{payload['preview_id']}")
    if resp.status != 200:
        raise AcceptanceError(f"读取预览失败: {resp.status} {resp.text[:300]}")
    return resp.json()


def patch_preview(port: int, token: str, preview_id: str, body: Dict[str, Any]):
    return api(port, token, "PATCH", f"/api/v1/previews/{preview_id}", body=body)


def confirm(port: int, token: str, preview_id: str, revision: int, *, choice: Optional[str] = None,
            key: Optional[str] = None, expect: int = 202):
    body: Dict[str, Any] = {"revision": revision, "idempotency_key": key or ("acc-" + uuid.uuid4().hex)}
    if choice is not None:
        body["conflict_choice"] = choice
    resp = api(port, token, "POST", f"/api/v1/previews/{preview_id}/confirm", body=body)
    if expect is not None and resp.status != expect:
        raise AcceptanceError(f"confirm 状态异常: {resp.status} {resp.text[:400]}")
    if resp.status == 202:
        job = wait_job(port, token, resp.json()["job_id"])
        if job.get("state") != "ready":
            raise AcceptanceError(f"confirm job 失败: {job}")
        return job
    return resp


def import_file(port: int, token: str, filename: str, data: bytes, *, kind: Optional[str] = None,
                fields: Optional[Dict[str, Optional[str]]] = None,
                patch_fn: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None,
                choice: Optional[str] = None, key: Optional[str] = None,
                max_patches: int = 6) -> Dict[str, Any]:
    """走完整真实导入链路：预览 → （可选 PATCH 修正）→ 确认 → 等 job；返回结果摘要。

    patch_fn(preview) 返回要 PATCH 的 body 或 None/{} 表示已可确认；每次 PATCH 后用返回的新摘要继续。
    """
    preview = preview_ready(port, token, filename, data, kind=kind, fields=fields)
    patches = 0
    while not preview.get("can_confirm") and patch_fn is not None and patches < max_patches:
        patch_body = patch_fn(preview)
        if not patch_body:
            break
        body = dict(patch_body)
        body.setdefault("revision", preview["revision"])
        resp = patch_preview(port, token, preview["preview_id"], body)
        if resp.status != 200:
            raise AcceptanceError(f"PATCH 预览失败: {resp.status} {resp.text[:400]}")
        preview = resp.json()
        patches += 1
    if not preview.get("can_confirm"):
        raise AcceptanceError(f"预览不可确认 {filename}: errors={preview.get('errors')} blocking={preview.get('blocking_reasons')}")
    job = confirm(port, token, preview["preview_id"], preview["revision"], choice=choice, key=key)
    return {"batch_id": job.get("result_id"), "preview": preview, "job": job, "preview_id": preview["preview_id"]}


def list_batches(port: int, token: str, query: str = "") -> Dict[str, Any]:
    resp = api(port, token, "GET", "/api/v1/batches" + (("?" + query) if query else ""))
    if resp.status != 200:
        raise AcceptanceError(f"批次列表失败: {resp.status} {resp.text[:300]}")
    return resp.json()


def list_scopes(port: int, token: str) -> Dict[str, Any]:
    resp = api(port, token, "GET", "/api/v1/scopes")
    if resp.status != 200:
        raise AcceptanceError(f"范围列表失败: {resp.status} {resp.text[:300]}")
    return resp.json()


def get_json(port: int, token: str, path: str) -> Dict[str, Any]:
    resp = api(port, token, "GET", path)
    if resp.status != 200:
        raise AcceptanceError(f"GET {path} 失败: {resp.status} {resp.text[:300]}")
    return resp.json()


def put_tracked(port: int, token: str, *, scope_id: str, term: str, label: Optional[str] = None,
                enabled: bool = True, note: str = "", tag: str = "重点") -> Dict[str, Any]:
    body: Dict[str, Any] = {"scope_id": scope_id, "term": term, "tag": tag, "enabled": enabled, "note": note}
    if label is not None:
        body["label"] = label
    resp = api(port, token, "PUT", "/api/v1/tracked", body=body)
    if resp.status != 200:
        raise AcceptanceError(f"PUT /tracked 失败: {resp.status} {resp.text[:300]}")
    return resp.json()


__all__ = [
    "AcceptanceError",
    "api",
    "wait_job",
    "upload_preview",
    "preview_ready",
    "patch_preview",
    "confirm",
    "import_file",
    "list_batches",
    "list_scopes",
    "get_json",
    "put_tracked",
    "DEFAULT_FIELDS",
    "XLSX_MIME",
]
