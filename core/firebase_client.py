from __future__ import annotations

import base64
import json
import re
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

import httpx
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pkcs1_15

from .parser import fold_vi, today_vietnam_iso

if TYPE_CHECKING:
    from .database import LocalDatabase

DRAFT_COLLECTION = "apartment_draft_inbox"
APARTMENTS_COLLECTION = "apartments"
DRAFT_STORAGE_PREFIX = "apartments/draft-inbox/"

_SCOPES = (
    "https://www.googleapis.com/auth/datastore "
    "https://www.googleapis.com/auth/devstorage.full_control"
)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def extract_storage_path_from_url(url: str) -> Optional[str]:
    if not url or not isinstance(url, str):
        return None
    try:
        parsed = urllib.parse.urlparse(url)
        m = re.search(r"/o/([^?]+)", parsed.path)
        if not m:
            return None
        return urllib.parse.unquote(m.group(1))
    except Exception:
        return None


def is_draft_storage_path(path_str: str) -> bool:
    return (
        isinstance(path_str, str)
        and path_str.startswith(DRAFT_STORAGE_PREFIX)
        and ".." not in path_str
        and not path_str.endswith("/")
    )


def is_apartment_storage_path(path_str: str) -> bool:
    return (
        isinstance(path_str, str)
        and path_str.startswith("apartments/")
        and ".." not in path_str
        and not path_str.endswith("/")
    )


def format_bytes(num_bytes: int | float) -> str:
    val = max(0.0, float(num_bytes or 0))
    if val < 1024:
        return f"{int(val)} B"
    if val < 1024 * 1024:
        return f"{val / 1024:.1f} KB"
    if val < 1024 * 1024 * 1024:
        return f"{val / (1024 * 1024):.2f} MB"
    return f"{val / (1024 * 1024 * 1024):.2f} GB"


def _to_fs_value(value: Any) -> Dict[str, Any]:
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_to_fs_value(v) for v in value]}}
    if isinstance(value, dict):
        return {
            "mapValue": {
                "fields": {str(k): _to_fs_value(v) for k, v in value.items()}
            }
        }
    return {"stringValue": str(value)}


def _from_fs_value(wrapped: Dict[str, Any]) -> Any:
    if not isinstance(wrapped, dict):
        return None
    if "nullValue" in wrapped:
        return None
    if "stringValue" in wrapped:
        return wrapped["stringValue"]
    if "booleanValue" in wrapped:
        return bool(wrapped["booleanValue"])
    if "integerValue" in wrapped:
        try:
            return int(wrapped["integerValue"])
        except (TypeError, ValueError):
            return 0
    if "doubleValue" in wrapped:
        try:
            return float(wrapped["doubleValue"])
        except (TypeError, ValueError):
            return 0.0
    if "timestampValue" in wrapped:
        return wrapped["timestampValue"]
    if "arrayValue" in wrapped:
        vals = wrapped["arrayValue"].get("values") or []
        return [_from_fs_value(v) for v in vals]
    if "mapValue" in wrapped:
        f = wrapped["mapValue"].get("fields") or {}
        return {k: _from_fs_value(v) for k, v in f.items()}
    return None


def _generate_search_keywords(text: str, max_gram: int = 4) -> List[str]:
    """Khớp logic `generateSearchKeywords` trong Apartment01 `src/lib/utils.ts`."""
    s = fold_vi(str(text or ""))
    s = re.sub(r"[/\\⁄∕|,\-_?.:;()\[\]{}#]+", " ", s)
    s = re.sub(r"(^|\s)(ngo|ngach|hem|kiet|so|sn)(\d)", r"\1\2 \3", s)
    s = re.sub(r"(\d)(?=[a-z]{3,})", r"\1 ", s)
    words = [w for w in s.split() if w]
    if not words:
        return []
    keywords = set(words)
    n = len(words)
    for i in range(n):
        combined = ""
        for j in range(i, min(i + max_gram, n)):
            combined = f"{combined} {words[j]}" if combined else words[j]
            keywords.add(combined)
    for kw in list(keywords):
        dotted = re.sub(r"\bd", "đ", kw)
        if dotted != kw:
            keywords.add(dotted)
    return sorted(keywords)


def _doc_to_dict(doc: Dict[str, Any]) -> Dict[str, Any]:
    name = str(doc.get("name") or "")
    doc_id = name.rsplit("/", 1)[-1] if "/" in name else name
    fields = doc.get("fields") or {}
    out = {k: _from_fs_value(v) for k, v in fields.items()}
    out["id"] = doc_id
    return out


class FirebaseRestClient:
    """
    Client nhẹ, không dùng gRPC (đóng gói PyInstaller .exe cực gọn & ổn định),
    gọi trực tiếp Google Cloud Firestore v1 & Cloud Storage JSON v1 bằng Service Account JWT RS256.
    """

    def __init__(self, service_account_path: str, storage_bucket: str = "") -> None:
        sa_path = Path(service_account_path)
        if not sa_path.is_file():
            raise FileNotFoundError(
                f"Không tìm thấy file Service Account: {service_account_path}"
            )
        sa = json.loads(sa_path.read_text(encoding="utf-8"))
        self.client_email: str = str(sa.get("client_email") or "").strip()
        private_key_pem: str = str(sa.get("private_key") or "").strip()
        self.project_id: str = str(sa.get("project_id") or "").strip()
        self.token_uri: str = str(
            sa.get("token_uri") or "https://oauth2.googleapis.com/token"
        ).strip()
        if not self.client_email or not private_key_pem or not self.project_id:
            raise ValueError("File serviceAccountKey.json thiếu client_email, private_key hoặc project_id.")

        self._rsa_key = RSA.import_key(private_key_pem)
        self.bucket_name: str = (
            storage_bucket.strip() or f"{self.project_id}.firebasestorage.app"
        )
        self._token_lock = threading.Lock()
        self._access_token: str = ""
        self._token_expiry: float = 0.0
        self.read_count: int = 0

        self._http = httpx.Client(
            timeout=httpx.Timeout(35.0, connect=12.0),
            limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        )

    def close(self) -> None:
        self._http.close()

    @property
    def _fs_base(self) -> str:
        return f"https://firestore.googleapis.com/v1/projects/{self.project_id}/databases/(default)/documents"

    def _get_access_token(self) -> str:
        with self._token_lock:
            now = time.time()
            if self._access_token and now < self._token_expiry - 180:
                return self._access_token

            iat = int(now)
            exp = iat + 3600
            header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
            payload = _b64url(
                json.dumps(
                    {
                        "iss": self.client_email,
                        "scope": _SCOPES,
                        "aud": self.token_uri,
                        "iat": iat,
                        "exp": exp,
                    }
                ).encode("utf-8")
            )
            signing_input = f"{header}.{payload}".encode("ascii")
            digest = SHA256.new(signing_input)
            signature = pkcs1_15.new(self._rsa_key).sign(digest)
            assertion = f"{header}.{payload}.{_b64url(signature)}"

            resp = self._http.post(
                self.token_uri,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Lỗi lấy token Google OAuth2 ({resp.status_code}): {resp.text[:250]}"
                )
            token_data = resp.json()
            self._access_token = token_data["access_token"]
            self._token_expiry = now + float(token_data.get("expires_in", 3600))
            return self._access_token

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        h = {"Authorization": f"Bearer {self._get_access_token()}"}
        if extra:
            h.update(extra)
        return h

    def test_connection(self) -> Dict[str, Any]:
        # Kiểm tra token + Storage bucket (0 Firestore reads!)
        self._get_access_token()
        b_url = f"https://storage.googleapis.com/storage/v1/b/{urllib.parse.quote(self.bucket_name, safe='')}"
        b_resp = self._http.get(b_url, headers=self._headers())
        if b_resp.status_code != 200:
            raise RuntimeError(
                f"Không truy cập được Storage bucket '{self.bucket_name}' ({b_resp.status_code})."
            )
        return {
            "project_id": self.project_id,
            "bucket": self.bucket_name,
            "sample_drafts": 0,
        }

    # ---------- Firestore ----------

    def get_doc(self, collection: str, doc_id: str) -> Optional[Dict[str, Any]]:
        url = f"{self._fs_base}/{collection}/{urllib.parse.quote(doc_id, safe='')}"
        resp = self._http.get(url, headers=self._headers())
        self.read_count += 1
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise RuntimeError(f"Firestore GET {collection}/{doc_id} lỗi ({resp.status_code}): {resp.text[:200]}")
        return _doc_to_dict(resp.json())

    def doc_exists(self, collection: str, doc_id: str) -> bool:
        url = f"{self._fs_base}/{collection}/{urllib.parse.quote(doc_id, safe='')}?mask.fieldPaths=id"
        resp = self._http.get(url, headers=self._headers())
        self.read_count += 1
        if resp.status_code == 404:
            return False
        if resp.status_code == 200:
            return True
        raise RuntimeError(f"Firestore check exists lỗi ({resp.status_code}): {resp.text[:180]}")

    def create_or_set_doc(
        self, collection: str, doc_id: str, data: Dict[str, Any], *, overwrite: bool = False
    ) -> None:
        fields = {k: _to_fs_value(v) for k, v in data.items()}
        url = f"{self._fs_base}/{collection}/{urllib.parse.quote(doc_id, safe='')}"
        params = {} if overwrite else {"currentDocument.exists": "false"}
        resp = self._http.patch(
            url,
            params=params,
            headers=self._headers({"Content-Type": "application/json"}),
            json={"fields": fields},
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(
                f"Firestore ghi {collection}/{doc_id} thất bại ({resp.status_code}): {resp.text[:250]}"
            )

    def patch_doc_fields(self, collection: str, doc_id: str, updates: Dict[str, Any]) -> None:
        fields = {k: _to_fs_value(v) for k, v in updates.items()}
        url = f"{self._fs_base}/{collection}/{urllib.parse.quote(doc_id, safe='')}"
        params = [("updateMask.fieldPaths", k) for k in updates.keys()]
        resp = self._http.patch(
            url,
            params=params,
            headers=self._headers({"Content-Type": "application/json"}),
            json={"fields": fields},
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Firestore cập nhật {collection}/{doc_id} lỗi ({resp.status_code}): {resp.text[:250]}"
            )

    def delete_doc(self, collection: str, doc_id: str) -> None:
        url = f"{self._fs_base}/{collection}/{urllib.parse.quote(doc_id, safe='')}"
        resp = self._http.delete(url, headers=self._headers())
        if resp.status_code not in (200, 204, 404):
            raise RuntimeError(
                f"Firestore xóa {collection}/{doc_id} lỗi ({resp.status_code}): {resp.text[:200]}"
            )

    def create_live_apartment_direct(
        self,
        apt: Dict[str, Any],
        *,
        apartment_id: Optional[str] = None,
        web_base_url: str = "",
        revalidate_secret: str = "",
        skip_revalidate: bool = False,
        retries: int = 3,
    ) -> Tuple[str, int]:
        """
        Đăng căn hộ trực tiếp lên collection `apartments` qua Firestore REST transaction
        để cấp mã `publicNumber` (HR-xxxxxx) đồng bộ với `listingCounters/apartments`.
        """
        apt_id = str(apartment_id or uuid.uuid4()).strip()
        doc_prefix = f"projects/{self.project_id}/databases/(default)/documents"
        apt_full_name = f"{doc_prefix}/{APARTMENTS_COLLECTION}/{apt_id}"
        counter_full_name = f"{doc_prefix}/listingCounters/apartments"

        title = str(apt.get("title") or "").strip()[:300]
        address = str(apt.get("address") or title).strip()[:500]
        district = str(apt.get("district") or "").strip()[:150]
        source_code = str(apt.get("sourceCode") or "").strip()[:100]
        phone = str(apt.get("landlordPhoneNumber") or "").strip()
        eff_status = str(apt.get("status") or "available").strip()
        if eff_status not in ("available", "rented"):
            eff_status = "available"
        avail_checked = str(apt.get("availabilityCheckedAt") or "").strip()
        if not avail_checked and eff_status == "available":
            avail_checked = today_vietnam_iso()

        kw = _generate_search_keywords(
            " ".join(p for p in (title, address, district, source_code, phone) if p)
        )

        last_err: Optional[Exception] = None
        for attempt in range(retries):
            try:
                begin_resp = self._http.post(
                    f"{self._fs_base}:beginTransaction",
                    headers=self._headers({"Content-Type": "application/json"}),
                    json={"options": {"readWrite": {}}},
                )
                if begin_resp.status_code != 200:
                    raise RuntimeError(
                        f"beginTransaction lỗi ({begin_resp.status_code}): {begin_resp.text[:200]}"
                    )
                tx_id = begin_resp.json().get("transaction")
                if not tx_id:
                    raise RuntimeError("Firestore không trả về transaction ID.")

                cnt_resp = self._http.get(
                    f"{self._fs_base}/listingCounters/apartments",
                    params={"transaction": tx_id},
                    headers=self._headers(),
                )
                self.read_count += 1
                if cnt_resp.status_code != 200:
                    raise RuntimeError(
                        f"Không đọc được listingCounters/apartments ({cnt_resp.status_code}): {cnt_resp.text[:200]}"
                    )
                cnt_doc = _doc_to_dict(cnt_resp.json())
                last_num = int(cnt_doc.get("last") or 0)
                public_number = last_num + 1

                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                apt_fields: Dict[str, Any] = {
                    "title": _to_fs_value(title),
                    "sourceCode": _to_fs_value(source_code),
                    "category": _to_fs_value(str(apt.get("category") or "condo")),
                    "roomType": _to_fs_value(str(apt.get("roomType") or "other")),
                    "district": _to_fs_value(district),
                    "area": _to_fs_value(float(apt.get("area") or 0)),
                    "price": _to_fs_value(float(apt.get("price") or 0)),
                    "commission": _to_fs_value(str(apt.get("commission") or "")),
                    "details": _to_fs_value(str(apt.get("details") or "")[:50000]),
                    "aiContent": {"nullValue": None},
                    "address": _to_fs_value(address),
                    "landlordPhoneNumber": _to_fs_value(phone),
                    "status": _to_fs_value(eff_status),
                    "tags": _to_fs_value(list(apt.get("tags") or [])),
                    "imageUrls": _to_fs_value(list(apt.get("imageUrls") or [])),
                    "serviceFees": _to_fs_value(str(apt.get("serviceFees") or "")),
                    "electricityFee": _to_fs_value(str(apt.get("electricityFee") or "")),
                    "waterFee": _to_fs_value(str(apt.get("waterFee") or "")),
                    "internetFee": _to_fs_value(str(apt.get("internetFee") or "")),
                    "deposit": _to_fs_value(str(apt.get("deposit") or "")),
                    "minimumLease": _to_fs_value(str(apt.get("minimumLease") or "")),
                    "availabilityCheckedAt": _to_fs_value(avail_checked),
                    "manualUnconfirmed": {"booleanValue": False},
                    "searchKeywords": _to_fs_value(kw),
                    "submissionStatus": _to_fs_value("published"),
                    "publicNumber": {"integerValue": str(public_number)},
                    "syncMeta": _to_fs_value(
                        {
                            "originType": "local",
                            "originSiteId": "tpsourcesync",
                            "originApartmentId": apt_id,
                        }
                    ),
                    "createdAt": {"timestampValue": now_iso},
                    "updatedAt": {"timestampValue": now_iso},
                }

                commit_body = {
                    "transaction": tx_id,
                    "writes": [
                        {
                            "update": {
                                "name": apt_full_name,
                                "fields": apt_fields,
                            },
                            "currentDocument": {"exists": False},
                        },
                        {
                            "update": {
                                "name": counter_full_name,
                                "fields": {
                                    "last": {"integerValue": str(public_number)},
                                    "updatedAt": {"timestampValue": now_iso},
                                },
                            },
                            "updateMask": {"fieldPaths": ["last", "updatedAt"]},
                        },
                    ],
                }
                commit_resp = self._http.post(
                    f"{self._fs_base}:commit",
                    headers=self._headers({"Content-Type": "application/json"}),
                    json=commit_body,
                )
                if commit_resp.status_code == 200:
                    if not skip_revalidate:
                        self._ping_revalidate(apt_id, web_base_url, revalidate_secret)
                    return apt_id, public_number

                if commit_resp.status_code in (409, 412) and attempt < retries - 1:
                    time.sleep(0.35 * (attempt + 1))
                    continue

                raise RuntimeError(
                    f"Commit đăng căn trực tiếp thất bại ({commit_resp.status_code}): {commit_resp.text[:250]}"
                )
            except Exception as exc:
                last_err = exc
                if attempt < retries - 1:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                raise

        raise last_err or RuntimeError("Không thể tạo căn hộ trực tiếp trên Firestore.")

    def list_drafts(self, limit: int = 2000) -> List[Dict[str, Any]]:
        url = f"{self._fs_base}:runQuery"
        body = {
            "structuredQuery": {
                "from": [{"collectionId": DRAFT_COLLECTION}],
                "orderBy": [
                    {"field": {"fieldPath": "createdAt"}, "direction": "DESCENDING"}
                ],
                "limit": max(1, min(2500, int(limit))),
            }
        }
        resp = self._http.post(
            url,
            headers=self._headers({"Content-Type": "application/json"}),
            json=body,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Firestore list_drafts lỗi ({resp.status_code}): {resp.text[:220]}")
        rows = resp.json()
        items: List[Dict[str, Any]] = []
        for entry in rows:
            doc = entry.get("document")
            if doc:
                items.append(_doc_to_dict(doc))
        self.read_count += max(1, len(items))
        return items

    def list_drafts_delta(self, since_iso: str, limit: int = 2000) -> List[Dict[str, Any]]:
        """Chỉ tải các bản nháp có updatedAt > since_iso (trừ lùi 60s để tránh lệch '+00:00' vs 'Z')."""
        cursor_str = since_iso
        try:
            dt = datetime.fromisoformat(str(since_iso).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            cursor_str = (dt.astimezone(timezone.utc) - timedelta(seconds=60)).strftime(
                "%Y-%m-%dT%H:%M:%S"
            )
        except Exception:
            pass
        url = f"{self._fs_base}:runQuery"
        body = {
            "structuredQuery": {
                "from": [{"collectionId": DRAFT_COLLECTION}],
                "where": {
                    "fieldFilter": {
                        "field": {"fieldPath": "updatedAt"},
                        "op": "GREATER_THAN",
                        "value": {"stringValue": cursor_str},
                    }
                },
                "orderBy": [
                    {"field": {"fieldPath": "updatedAt"}, "direction": "DESCENDING"}
                ],
                "limit": max(1, min(2500, int(limit))),
            }
        }
        resp = self._http.post(
            url,
            headers=self._headers({"Content-Type": "application/json"}),
            json=body,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Firestore list_drafts_delta lỗi ({resp.status_code}): {resp.text[:220]}"
            )
        items: List[Dict[str, Any]] = []
        for entry in resp.json():
            doc = entry.get("document")
            if doc:
                items.append(_doc_to_dict(doc))
        self.read_count += max(1, len(items))
        return items

    def push_apartment_to_top(
        self,
        apartment_id: str,
        *,
        web_base_url: str = "",
        revalidate_secret: str = "",
    ) -> str:
        """
        Đẩy căn hộ đã đăng trên web lên đầu trang (khớp 100% logic `pushApartmentClient` của Apartment01):
          - status = "available"
          - availabilityCheckedAt = ngày hôm nay (giờ VN)
          - isPushRequested = false
          - createdAt = updatedAt = timestamp hiện tại (UTC RFC3339)
        Nếu cấu hình `revalidate_secret` sẽ tự ping `/api/revalidate` làm mới cache Next.js.
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        today_vn = today_vietnam_iso()
        url = f"{self._fs_base}/{APARTMENTS_COLLECTION}/{urllib.parse.quote(apartment_id, safe='')}"
        updates = {
            "status": {"stringValue": "available"},
            "manualUnconfirmed": {"booleanValue": False},
            "availabilityCheckedAt": {"stringValue": today_vn},
            "isPushRequested": {"booleanValue": False},
            "createdAt": {"timestampValue": now_iso},
            "updatedAt": {"timestampValue": now_iso},
        }
        params = [("updateMask.fieldPaths", k) for k in updates.keys()]
        resp = self._http.patch(
            url,
            params=params,
            headers=self._headers({"Content-Type": "application/json"}),
            json={"fields": updates},
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Push căn {apartment_id} lên đầu thất bại ({resp.status_code}): {resp.text[:220]}"
            )

        self._ping_revalidate(apartment_id, web_base_url, revalidate_secret)
        return now_iso

    def _ping_revalidate(
        self,
        apartment_id: str,
        web_base_url: str = "",
        revalidate_secret: str = "",
    ) -> None:
        if not (web_base_url and revalidate_secret):
            return
        try:
            rev_url = f"{web_base_url.rstrip('/')}/api/revalidate"
            self._http.post(
                rev_url,
                headers={
                    "Authorization": f"Bearer {revalidate_secret}",
                    "Content-Type": "application/json",
                },
                json={"apartmentId": apartment_id},
                timeout=5.0,
            )
        except Exception:
            pass

    def revalidate_apartments_batch(
        self,
        apartment_ids: List[str],
        web_base_url: str = "",
        revalidate_secret: str = "",
    ) -> None:
        ids = [str(i).strip() for i in (apartment_ids or []) if str(i or "").strip()]
        if not (ids and web_base_url and revalidate_secret):
            return
        try:
            rev_url = f"{web_base_url.rstrip('/')}/api/revalidate"
            self._http.post(
                rev_url,
                headers={
                    "Authorization": f"Bearer {revalidate_secret}",
                    "Content-Type": "application/json",
                },
                json={
                    "apartmentId": ids[0] if len(ids) == 1 else None,
                    "apartmentIds": ids,
                },
                timeout=8.0,
            )
        except Exception:
            pass

    def update_apartment_phone(
        self,
        apartment_id: str,
        new_phone: str,
        *,
        new_address: Optional[str] = None,
        search_keywords: Optional[List[str]] = None,
        web_base_url: str = "",
        revalidate_secret: str = "",
        skip_revalidate: bool = False,
    ) -> str:
        """
        Cập nhật trường `landlordPhoneNumber` (Số liên hệ hiển thị) + `updatedAt` trên `apartments/{id}`
        (tùy chọn đồng bộ luôn `address` = Địa chỉ chính xác và làm mới `searchKeywords` trong cùng 1 PATCH).
        KHÔNG đụng `title` (địa chỉ hiển thị công khai), `landlordContacts`, `status` hay `createdAt`.
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        url = f"{self._fs_base}/{APARTMENTS_COLLECTION}/{urllib.parse.quote(apartment_id, safe='')}"
        updates: Dict[str, Any] = {
            "landlordPhoneNumber": {"stringValue": str(new_phone or "").strip()},
            "updatedAt": {"timestampValue": now_iso},
        }
        if new_address is not None:
            clean_addr = str(new_address or "").strip()
            if clean_addr:
                updates["address"] = {"stringValue": clean_addr[:500]}
        if search_keywords is not None:
            clean_kw = [str(k).strip() for k in search_keywords if str(k or "").strip()]
            updates["searchKeywords"] = _to_fs_value(clean_kw)
        params = [("updateMask.fieldPaths", k) for k in updates.keys()]
        resp = self._http.patch(
            url,
            params=params,
            headers=self._headers({"Content-Type": "application/json"}),
            json={"fields": updates},
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Cập nhật SĐT căn {apartment_id} thất bại ({resp.status_code}): {resp.text[:220]}"
            )
        if not skip_revalidate:
            self._ping_revalidate(apartment_id, web_base_url, revalidate_secret)
        return now_iso

    _LIVE_LITE_FIELDS = (
        "title",
        "address",
        "district",
        "sourceCode",
        "publicNumber",
        "price",
        "area",
        "roomType",
        "category",
        "status",
        "manualUnconfirmed",
        "submissionStatus",
        "availabilityCheckedAt",
        "createdAt",
        "updatedAt",
        "details",
        "landlordPhoneNumber",
    )

    def list_live_apartments_lite(
        self, limit: int = 3000, *, include_images: bool = True
    ) -> List[Dict[str, Any]]:
        """Tải danh sách rút gọn căn hộ đã có trên web để kiểm tra trùng nhanh trước khi upload ảnh."""
        url = f"{self._fs_base}/{APARTMENTS_COLLECTION}"
        field_paths = list(self._LIVE_LITE_FIELDS)
        if include_images:
            field_paths.append("imageUrls")
        items: List[Dict[str, Any]] = []
        page_token: Optional[str] = None

        while len(items) < limit:
            page_size = min(300, limit - len(items))
            params: List[Tuple[str, str]] = [("pageSize", str(page_size))]
            for fp in field_paths:
                params.append(("mask.fieldPaths", fp))
            if page_token:
                params.append(("pageToken", page_token))

            resp = self._http.get(url, params=params, headers=self._headers())
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Không tải được danh sách apartments ({resp.status_code}): {resp.text[:220]}"
                )
            data = resp.json()
            docs = data.get("documents") or []
            self.read_count += len(docs)
            for d in docs:
                items.append(_doc_to_dict(d))
            page_token = data.get("nextPageToken")
            if not page_token or not docs:
                break
        return items

    def list_live_apartments_delta(
        self, since_iso: str, limit: int = 2000
    ) -> List[Dict[str, Any]]:
        """Chỉ tải các căn hộ live có updatedAt > since_iso (dùng timestampValue + select projection)."""
        dt = datetime.fromisoformat(str(since_iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        cursor_rfc3339 = (dt.astimezone(timezone.utc) - timedelta(seconds=30)).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ"
        )
        url = f"{self._fs_base}:runQuery"
        body = {
            "structuredQuery": {
                "select": {
                    "fields": [{"fieldPath": fp} for fp in self._LIVE_LITE_FIELDS]
                },
                "from": [{"collectionId": APARTMENTS_COLLECTION}],
                "where": {
                    "fieldFilter": {
                        "field": {"fieldPath": "updatedAt"},
                        "op": "GREATER_THAN",
                        "value": {"timestampValue": cursor_rfc3339},
                    }
                },
                "orderBy": [
                    {"field": {"fieldPath": "updatedAt"}, "direction": "DESCENDING"}
                ],
                "limit": max(1, min(3000, int(limit))),
            }
        }
        resp = self._http.post(
            url,
            headers=self._headers({"Content-Type": "application/json"}),
            json=body,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Firestore list_live_apartments_delta lỗi ({resp.status_code}): {resp.text[:220]}"
            )
        items: List[Dict[str, Any]] = []
        for entry in resp.json():
            doc = entry.get("document")
            if doc:
                items.append(_doc_to_dict(doc))
        self.read_count += max(1, len(items))
        return items

    @staticmethod
    def _is_stale_iso(iso_str: str, max_hours: int) -> bool:
        if not iso_str:
            return True
        try:
            dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_h = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() / 3600.0
            return age_h >= float(max_hours)
        except Exception:
            return True

    def sync_live_cache(
        self,
        db: "LocalDatabase",
        *,
        force_full: bool = False,
        full_refresh_hours: int = 168,
        limit: int = 6000,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Đồng bộ kho căn hộ live vào SQLite local:
          - Lần đầu (hoặc force_full / quá hạn `full_refresh_hours`): quét full 1 lần.
          - Các lần sau: chỉ query delta `updatedAt > last_live_sync_iso` (thường 0–15 reads!).
        """
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        cached_cnt = db.get_live_cache_count()
        last_sync = db.get_meta("last_live_sync_iso", "")
        last_full = db.get_meta("last_live_full_iso", "")
        need_full = (
            force_full
            or cached_cnt == 0
            or not last_sync
            or self._is_stale_iso(last_full, full_refresh_hours)
        )
        before_reads = self.read_count
        if need_full:
            items = self.list_live_apartments_lite(limit=limit, include_images=False)
            db.replace_live_cache(items)
            db.set_meta("last_live_sync_iso", now_iso)
            db.set_meta("last_live_full_iso", now_iso)
            reads = self.read_count - before_reads
            return items, {"mode": "full", "fetched": len(items), "total": len(items), "reads": reads, "saved": 0}

        try:
            delta = self.list_live_apartments_delta(last_sync, limit=2000)
            if delta:
                db.upsert_live_cache(delta)
            db.set_meta("last_live_sync_iso", now_iso)
            all_items = db.get_all_live_cache()
            reads = self.read_count - before_reads
            saved = max(0, len(all_items) - reads)
            db.add_reads_saved(saved)
            return all_items, {
                "mode": "delta",
                "fetched": len(delta),
                "total": len(all_items),
                "reads": reads,
                "saved": saved,
            }
        except Exception:
            # Fallback an toàn nếu query delta lỗi
            items = self.list_live_apartments_lite(limit=limit, include_images=False)
            db.replace_live_cache(items)
            db.set_meta("last_live_sync_iso", now_iso)
            db.set_meta("last_live_full_iso", now_iso)
            reads = self.read_count - before_reads
            return items, {"mode": "full_fallback", "fetched": len(items), "total": len(items), "reads": reads, "saved": 0}

    def sync_inbox_cache(
        self,
        db: "LocalDatabase",
        *,
        force_full: bool = False,
        full_refresh_hours: int = 168,
        limit: int = 2000,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Đồng bộ Hộp thư nháp (`apartment_draft_inbox`) vào SQLite local:
          - Lần đầu / force_full: tải full 1 lần.
          - Các lần sau: chỉ query delta `updatedAt > last_inbox_sync_iso`.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        cached_cnt = db.get_inbox_cache_count()
        last_sync = db.get_meta("last_inbox_sync_iso", "")
        last_full = db.get_meta("last_inbox_full_iso", "")
        need_full = (
            force_full
            or cached_cnt == 0
            or not last_sync
            or self._is_stale_iso(last_full, full_refresh_hours)
        )
        before_reads = self.read_count
        if need_full:
            items = self.list_drafts(limit=limit)
            db.replace_inbox_cache(items)
            db.set_meta("last_inbox_sync_iso", now_iso)
            db.set_meta("last_inbox_full_iso", now_iso)
            reads = self.read_count - before_reads
            return items, {"mode": "full", "fetched": len(items), "total": len(items), "reads": reads, "saved": 0}

        try:
            delta = self.list_drafts_delta(last_sync, limit=2000)
            if delta:
                db.upsert_inbox_cache(delta)
            db.set_meta("last_inbox_sync_iso", now_iso)
            all_items = db.get_all_inbox_cache()
            reads = self.read_count - before_reads
            saved = max(0, len(all_items) - reads)
            db.add_reads_saved(saved)
            return all_items, {
                "mode": "delta",
                "fetched": len(delta),
                "total": len(all_items),
                "reads": reads,
                "saved": saved,
            }
        except Exception:
            items = self.list_drafts(limit=limit)
            db.replace_inbox_cache(items)
            db.set_meta("last_inbox_sync_iso", now_iso)
            db.set_meta("last_inbox_full_iso", now_iso)
            reads = self.read_count - before_reads
            return items, {"mode": "full_fallback", "fetched": len(items), "total": len(items), "reads": reads, "saved": 0}

    def delete_live_apartment_full(
        self,
        apartment_id: str,
        *,
        web_base_url: str = "",
        revalidate_secret: str = "",
    ) -> Dict[str, Any]:
        """Xóa vĩnh viễn 1 căn live: apartments/{id} + toàn bộ ảnh Storage + landlordContacts/apartments~{id}."""
        aid = str(apartment_id or "").strip()
        if not aid:
            raise ValueError("Thiếu mã căn hộ cần xóa.")
        apt_doc = self.get_doc(APARTMENTS_COLLECTION, aid)
        if not apt_doc:
            return {"deleted": False, "deletedImages": 0, "failedImages": 0}
        paths = set()
        for u in apt_doc.get("imageUrls") or []:
            p = extract_storage_path_from_url(str(u))
            if p and is_apartment_storage_path(p):
                paths.add(p)
        self.delete_doc(APARTMENTS_COLLECTION, aid)
        try:
            self.delete_doc("landlordContacts", f"apartments~{aid}")
        except Exception:
            pass
        deleted_images = 0
        failed_images = 0
        for p in paths:
            try:
                if self.delete_storage_object(p):
                    deleted_images += 1
            except Exception:
                failed_images += 1
        self._ping_revalidate(aid, web_base_url, revalidate_secret)
        return {
            "deleted": True,
            "deletedImages": deleted_images,
            "failedImages": failed_images,
        }

    # ---------- Cloud Storage ----------

    def upload_image_bytes(
        self,
        object_path: str,
        image_bytes: bytes,
        content_type: str = "image/jpeg",
        retries: int = 2,
    ) -> Tuple[str, str, int]:
        token = str(uuid.uuid4())
        metadata = json.dumps(
            {
                "name": object_path,
                "contentType": content_type,
                "cacheControl": "public, max-age=31536000",
                "metadata": {"firebaseStorageDownloadTokens": token},
            }
        ).encode("utf-8")

        boundary = f"tpsync_{uuid.uuid4().hex}"
        body = (
            f"--{boundary}\r\n"
            f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
        ).encode("utf-8") + metadata + (
            f"\r\n--{boundary}\r\n"
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8") + image_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        upload_url = (
            f"https://storage.googleapis.com/upload/storage/v1/b/"
            f"{urllib.parse.quote(self.bucket_name, safe='')}/o?uploadType=multipart"
        )

        last_err: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                resp = self._http.post(
                    upload_url,
                    headers=self._headers(
                        {"Content-Type": f"multipart/related; boundary={boundary}"}
                    ),
                    content=body,
                )
                if resp.status_code in (200, 201):
                    encoded = urllib.parse.quote(object_path, safe="")
                    download_url = (
                        f"https://firebasestorage.googleapis.com/v0/b/"
                        f"{self.bucket_name}/o/{encoded}?alt=media&token={token}"
                    )
                    return download_url, object_path, len(image_bytes)
                last_err = RuntimeError(
                    f"Storage upload lỗi ({resp.status_code}): {resp.text[:220]}"
                )
            except Exception as exc:
                last_err = exc
            if attempt < retries:
                time.sleep(0.7 * (attempt + 1))

        raise last_err or RuntimeError("Upload ảnh lên Firebase Storage thất bại.")

    def delete_storage_object(self, object_path: str) -> bool:
        encoded = urllib.parse.quote(object_path, safe="")
        url = (
            f"https://storage.googleapis.com/storage/v1/b/"
            f"{urllib.parse.quote(self.bucket_name, safe='')}/o/{encoded}"
        )
        resp = self._http.delete(url, headers=self._headers())
        if resp.status_code in (200, 204):
            return True
        if resp.status_code == 404:
            return False
        raise RuntimeError(
            f"Xóa Storage object '{object_path}' lỗi ({resp.status_code}): {resp.text[:180]}"
        )

    def list_storage_objects(self, prefix: str = DRAFT_STORAGE_PREFIX) -> List[Dict[str, Any]]:
        url = (
            f"https://storage.googleapis.com/storage/v1/b/"
            f"{urllib.parse.quote(self.bucket_name, safe='')}/o"
        )
        result: List[Dict[str, Any]] = []
        page_token: Optional[str] = None
        while True:
            params: Dict[str, str] = {"prefix": prefix, "maxResults": "1000"}
            if page_token:
                params["pageToken"] = page_token
            resp = self._http.get(url, params=params, headers=self._headers())
            if resp.status_code != 200:
                raise RuntimeError(
                    f"Không liệt kê được Storage ({resp.status_code}): {resp.text[:200]}"
                )
            data = resp.json()
            for it in data.get("items") or []:
                name = str(it.get("name") or "")
                if not name or name.endswith("/"):
                    continue
                result.append(
                    {
                        "name": name,
                        "size": int(it.get("size") or 0),
                        "updated": str(it.get("updated") or ""),
                        "contentType": str(it.get("contentType") or ""),
                    }
                )
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return result

    def inspect_draft_storage(self) -> Dict[str, Any]:
        files = self.list_storage_objects(DRAFT_STORAGE_PREFIX)
        drafts = self.list_drafts(limit=2000)
        apartments = self.list_live_apartments_lite(limit=3000)

        referenced = set()
        for d in drafts:
            for p in d.get("storagePaths") or []:
                if isinstance(p, str):
                    referenced.add(p)
            apt = d.get("apartment") or {}
            for u in apt.get("imageUrls") or []:
                p = extract_storage_path_from_url(str(u))
                if p:
                    referenced.add(p)

        for a in apartments:
            for u in a.get("imageUrls") or []:
                p = extract_storage_path_from_url(str(u))
                if p and is_draft_storage_path(p):
                    referenced.add(p)

        total_bytes = 0
        ref_files = 0
        ref_bytes = 0
        orphan_paths: List[str] = []
        orphan_bytes = 0
        for f in files:
            name = f["name"]
            size = int(f["size"])
            total_bytes += size
            if name in referenced:
                ref_files += 1
                ref_bytes += size
            else:
                orphan_paths.append(name)
                orphan_bytes += size

        return {
            "bucket": self.bucket_name,
            "totalFiles": len(files),
            "totalBytes": total_bytes,
            "referencedFiles": ref_files,
            "referencedBytes": ref_bytes,
            "orphanFiles": len(orphan_paths),
            "orphanBytes": orphan_bytes,
            "orphanPaths": orphan_paths,
        }

    def clean_orphan_storage(self, orphan_paths: List[str]) -> Tuple[int, int]:
        deleted = 0
        failed = 0
        for p in orphan_paths:
            if not is_draft_storage_path(p):
                continue
            try:
                if self.delete_storage_object(p):
                    deleted += 1
            except Exception:
                failed += 1
        return deleted, failed

    def purge_draft(
        self, item: Dict[str, Any], *, delete_published_apartment: bool = False
    ) -> Dict[str, Any]:
        """
        Xóa sạch 1 bản nháp khỏi Firestore + Firebase Storage.
        Nếu delete_published_apartment=True và bản nháp đã đăng live,
        xóa luôn căn đó khỏi `apartments`, `landlordContacts` và toàn bộ ảnh của căn.
        """
        draft_id = str(item.get("id") or "")
        review_status = str(item.get("reviewStatus") or "pending")
        pub_id = str(item.get("publishedApartmentId") or "")
        is_published = review_status == "published" and bool(pub_id)

        deleted_images = 0
        failed_images = 0
        deleted_apartment_id = ""

        paths = set(str(p) for p in (item.get("storagePaths") or []) if p)

        if is_published and delete_published_apartment:
            apt_doc = self.get_doc(APARTMENTS_COLLECTION, pub_id)
            if apt_doc:
                for u in apt_doc.get("imageUrls") or []:
                    p = extract_storage_path_from_url(str(u))
                    if p and is_apartment_storage_path(p):
                        paths.add(p)
                self.delete_doc(APARTMENTS_COLLECTION, pub_id)
                deleted_apartment_id = pub_id
                try:
                    self.delete_doc("landlordContacts", f"apartments~{pub_id}")
                except Exception:
                    pass
            for p in paths:
                if not is_apartment_storage_path(p):
                    continue
                try:
                    if self.delete_storage_object(p):
                        deleted_images += 1
                except Exception:
                    failed_images += 1
        elif not is_published:
            apt = item.get("apartment") or {}
            for u in apt.get("imageUrls") or []:
                p = extract_storage_path_from_url(str(u))
                if p and is_draft_storage_path(p):
                    paths.add(p)
            for p in paths:
                if not is_draft_storage_path(p):
                    continue
                try:
                    if self.delete_storage_object(p):
                        deleted_images += 1
                except Exception:
                    failed_images += 1

        if draft_id:
            self.delete_doc(DRAFT_COLLECTION, draft_id)

        return {
            "deletedImages": deleted_images,
            "failedImages": failed_images,
            "deletedApartmentId": deleted_apartment_id,
        }


def upload_images_parallel(
    fb: Any,
    items: List[Tuple[str, bytes, str]],
    *,
    max_workers: int = 5,
    on_progress: Optional[Callable[[int, int, int], None]] = None,
) -> Tuple[List[str], List[str], int]:
    """
    Upload song song danh sách `(object_path, data, content_type)` lên Firebase Storage qua `fb.upload_image_bytes`,
    giữ nguyên thứ tự ảnh và tự rollback xóa các file đã lên nếu có ảnh bị lỗi.
    """
    total = len(items)
    if total == 0:
        return [], [], 0

    if total == 1:
        obj_path, data, content_type = items[0]
        url, saved_path, nbytes = fb.upload_image_bytes(obj_path, data, content_type)
        if on_progress:
            on_progress(1, 1, nbytes)
        return [url], [saved_path], nbytes

    results: List[Optional[Tuple[str, str, int]]] = [None] * total
    lock = threading.Lock()
    done_count = 0
    bytes_so_far = 0

    def _upload_one(idx: int, obj_path: str, data: bytes, ct: str) -> None:
        nonlocal done_count, bytes_so_far
        url, saved_path, nbytes = fb.upload_image_bytes(obj_path, data, ct)
        with lock:
            results[idx] = (url, saved_path, nbytes)
            done_count += 1
            bytes_so_far += nbytes
            if on_progress:
                on_progress(done_count, total, bytes_so_far)

    workers = max(1, min(int(max_workers or 5), total))
    first_err: Optional[Exception] = None
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [
            pool.submit(_upload_one, i, p, d, ct)
            for i, (p, d, ct) in enumerate(items)
        ]
        for fut in as_completed(futs):
            try:
                fut.result()
            except Exception as exc:
                if first_err is None:
                    first_err = exc

    if first_err is not None:
        for res in results:
            if res is not None:
                try:
                    fb.delete_storage_object(res[1])
                except Exception:
                    pass
        raise first_err

    urls = [r[0] for r in results if r is not None]
    paths = [r[1] for r in results if r is not None]
    total_bytes = sum(r[2] for r in results if r is not None)
    return urls, paths, total_bytes
