"""Evidence manifests and case bundles (program Module 11, M11.08).

A manifest is a structured inventory of a case's evidence (ids, SHA-256, sizes, metadata, record digests,
latest integrity results), its derived runs (algorithm versions, output hashes) and the custody head.
It is identified by the SHA-256 of its canonical JSON and, when a key is configured, carries an
HMAC-SHA256 tag (a keyed MAC: verifiable by key holders only, not a public-key signature).

A bundle is a zip: ``manifest.json``, ``custody.json``, one ``lineage/<evidence>.json`` per item, optionally
the originals (``originals/<evidence>/<name>``), and ``index.json`` listing each file's SHA-256, with
``index.mac.json`` over the index. ``verify_bundle`` re-checks every file, the index MAC, the manifest digest
and MAC, each original against its manifest hash and, inside TRINETRA, each manifest hash against the store.
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone

from dfap.trinetra.errors import ValidationFailed
from dfap.trinetra.evidence.schema import canonical_json, sha256_text
from dfap.trinetra.custody.hashing import verify_evidence

SCHEMA = "trinetra.manifest.v1"
MAX_BUNDLE_BYTES = 512 * 1024 * 1024
MAX_FILES = 10_000


def _now():
    return datetime.now(timezone.utc).isoformat()


def build(svc, case_id, actor) -> dict:
    db = svc.repository.connection
    with svc.repository.lock:
        rows = db.execute("SELECT evidence_id, source_name, source_sha256, size_bytes, detected_format, detected_domain, "
                          "status, evidence_basis, grant_id, received_by, received_at FROM trinetra_evidence WHERE "
                          "case_id=? ORDER BY received_at, evidence_id", (case_id,)).fetchall()
        evidence = []
        for r in rows:
            recs = [x["row_sha256"] for x in db.execute("SELECT row_sha256 FROM trinetra_records WHERE evidence_id=? "
                                                        "ORDER BY record_index", (r["evidence_id"],))]
            check = db.execute("SELECT result, checked_at FROM trinetra_integrity_checks WHERE evidence_id=? ORDER BY "
                               "checked_at DESC LIMIT 1", (r["evidence_id"],)).fetchone()
            evidence.append({**dict(r), "records": len(recs), "records_digest": sha256_text("\n".join(recs)),
                             "integrity": check["result"] if check else "NOT_YET_VERIFIED",
                             "integrity_checked_at": check["checked_at"] if check else None})
    svc.custody.sync()
    manifest = {"schema": SCHEMA, "case_id": case_id, "generated_at": _now(), "generated_by": actor,
                "evidence": evidence,
                "derived_runs": [{k: r[k] for k in ("kind", "version", "agent_id", "algorithm_version", "output_sha256",
                                                    "input_digest", "created_at")} for r in svc._runs(case_id)],
                "custody_head": svc.custody.head(case_id),
                "statement": "This manifest records hashes and metadata. Matching hashes show the bytes are unchanged; "
                             "they do not establish authenticity, truth or legal admissibility."}
    digest = sha256_text(canonical_json(manifest))
    mac = svc.custody.sign(f"manifest:{digest}")
    return {**manifest, "manifest_sha256": digest,
            "mac": {"algorithm": "HMAC-SHA256", "key_id": svc.custody.key_id, "value": mac} if mac else None}


def verify_manifest(svc, manifest: dict, case_id=None) -> dict:
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
        raise ValidationFailed("Not a TRINETRA manifest")
    body = {k: v for k, v in manifest.items() if k not in ("manifest_sha256", "mac")}
    problems = []
    digest = sha256_text(canonical_json(body))
    if digest != manifest.get("manifest_sha256"):
        problems.append({"code": "MANIFEST_DIGEST_MISMATCH"})
    mac = manifest.get("mac")
    mac_ok = None
    if mac:
        mac_ok = mac.get("key_id") == svc.custody.key_id and svc.custody.check_signature(f"manifest:{digest}",
                                                                                          mac.get("value"))
        if not mac_ok:
            problems.append({"code": "MANIFEST_MAC_INVALID"})
    store = []
    if case_id is not None:
        if manifest.get("case_id") != case_id:
            problems.append({"code": "CASE_MISMATCH"})
        for e in manifest.get("evidence", []):
            try:
                res = verify_evidence(svc.repository, case_id, e["evidence_id"])
            except KeyError:
                problems.append({"code": "EVIDENCE_MISSING", "evidence_id": e["evidence_id"]})
                continue
            ok = res["sha256_recomputed"] == e["source_sha256"] == res["sha256_recorded"] and res["result"] == "VERIFIED"
            store.append({"evidence_id": e["evidence_id"], "matches_store": ok})
            if not ok:
                problems.append({"code": "EVIDENCE_HASH_MISMATCH", "evidence_id": e["evidence_id"]})
    return {"valid": not problems, "manifest_sha256": manifest.get("manifest_sha256"), "recomputed_sha256": digest,
            "mac_verified": mac_ok, "evidence_checked": len(store), "store": store, "problems": problems}


def _safe(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    return keep.strip("._") or "file"


def bundle(svc, case_id, actor, *, include_originals=False) -> tuple[bytes, dict]:
    manifest = build(svc, case_id, actor)
    files = {"manifest.json": json.dumps(manifest, indent=2, sort_keys=True).encode()}
    custody = {"events": svc.custody.events(case_id), "verification": svc.custody.verify(case_id)}
    files["custody.json"] = json.dumps(custody, indent=2, sort_keys=True, default=str).encode()
    db = svc.repository.connection
    for e in manifest["evidence"]:
        with svc.repository.lock:
            hist = [dict(r) for r in db.execute("SELECT sequence, at, actor, action FROM trinetra_processing_history "
                                                "WHERE evidence_id=? ORDER BY sequence", (e["evidence_id"],))]
        files[f"lineage/{e['evidence_id']}.json"] = json.dumps(
            {"evidence_id": e["evidence_id"], "source_sha256": e["source_sha256"], "processing_history": hist,
             "derived_runs": manifest["derived_runs"]}, indent=2, sort_keys=True).encode()
        if include_originals:
            with svc.repository.lock:
                raw = db.execute("SELECT raw, case_id, evidence_id, source_sha256 FROM trinetra_evidence WHERE "
                                 "evidence_id=?", (e["evidence_id"],)).fetchone()
            from dfap.trinetra.security.crypto import cipher_for, evidence_aad, open_blob
            files[f"originals/{e['evidence_id']}/{_safe(e['source_name'])}"] = open_blob(
                cipher_for(svc.repository), raw["raw"], evidence_aad(raw["case_id"], raw["evidence_id"],
                                                                     raw["source_sha256"]))
    index = {"schema": "trinetra.bundle.v1", "case_id": case_id, "created_at": manifest["generated_at"],
             "created_by": actor, "manifest_sha256": manifest["manifest_sha256"], "includes_originals": include_originals,
             "files": {p: hashlib.sha256(b).hexdigest() for p, b in sorted(files.items())}}
    index_bytes = json.dumps(index, indent=2, sort_keys=True).encode()
    index_sha = hashlib.sha256(index_bytes).hexdigest()
    mac = svc.custody.sign(f"bundle-index:{index_sha}")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, data in sorted({**files, "index.json": index_bytes,
                                  "index.mac.json": json.dumps({"algorithm": "HMAC-SHA256" if mac else "NONE",
                                                                "key_id": svc.custody.key_id, "index_sha256": index_sha,
                                                                "value": mac}).encode()}.items()):
            info = zipfile.ZipInfo(path, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    data = out.getvalue()
    return data, {"manifest_sha256": manifest["manifest_sha256"], "index_sha256": index_sha, "files": len(files),
                  "includes_originals": include_originals, "bundle_sha256": hashlib.sha256(data).hexdigest(),
                  "evidence": len(manifest["evidence"])}


def verify_bundle(svc, raw: bytes, case_id=None) -> dict:
    if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) > MAX_BUNDLE_BYTES:
        raise ValidationFailed("A bundle zip (up to 512 MiB) is required")
    problems = []
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise ValidationFailed("Not a zip archive") from None
    with z:
        names = z.namelist()
        if len(names) > MAX_FILES or any(n.startswith("/") or ".." in n.split("/") for n in names):
            raise ValidationFailed("Unsafe bundle paths")
        if sum(i.file_size for i in z.infolist()) > MAX_BUNDLE_BYTES:
            raise ValidationFailed("Bundle expands beyond the size limit")
        if "index.json" not in names or "manifest.json" not in names:
            raise ValidationFailed("Bundle has no index or manifest")
        index_bytes = z.read("index.json")
        index = json.loads(index_bytes)
        index_sha = hashlib.sha256(index_bytes).hexdigest()
        mac = json.loads(z.read("index.mac.json")) if "index.mac.json" in names else {}
        mac_ok = None
        if mac.get("value"):
            mac_ok = (mac.get("index_sha256") == index_sha and mac.get("key_id") == svc.custody.key_id
                      and svc.custody.check_signature(f"bundle-index:{index_sha}", mac["value"]))
            if not mac_ok:
                problems.append({"code": "INDEX_MAC_INVALID"})
        listed = index.get("files", {})
        extra = set(names) - set(listed) - {"index.json", "index.mac.json"}
        if extra:
            problems.append({"code": "UNLISTED_FILES", "files": sorted(extra)[:20]})
        for path, sha in listed.items():
            if path not in names:
                problems.append({"code": "FILE_MISSING", "file": path})
            elif hashlib.sha256(z.read(path)).hexdigest() != sha:
                problems.append({"code": "FILE_HASH_MISMATCH", "file": path})
        manifest = json.loads(z.read("manifest.json"))
        if manifest.get("manifest_sha256") != index.get("manifest_sha256"):
            problems.append({"code": "MANIFEST_NOT_INDEXED"})
        mv = verify_manifest(svc, manifest, case_id)
        problems += mv["problems"]
        by_id = {e["evidence_id"]: e for e in manifest.get("evidence", [])}
        originals = 0
        for path in names:
            if path.startswith("originals/"):
                ev_id = path.split("/")[1]
                originals += 1
                if ev_id not in by_id or hashlib.sha256(z.read(path)).hexdigest() != by_id[ev_id]["source_sha256"]:
                    problems.append({"code": "ORIGINAL_HASH_MISMATCH", "file": path})
    return {"valid": not problems, "index_sha256": index_sha, "index_mac_verified": mac_ok,
            "manifest_sha256": manifest.get("manifest_sha256"), "manifest_mac_verified": mv["mac_verified"],
            "files_checked": len(listed), "originals_checked": originals,
            "store_checked": mv["evidence_checked"], "problems": problems,
            "meaning": "A valid bundle is byte-identical to what TRINETRA exported and its originals match the "
                       "hashes recorded at acquisition. This does not establish authenticity, truth or admissibility."}
