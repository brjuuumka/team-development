"""Independent blockchain node with Sprint 5 Consensus (Quorum 2/3)."""

from __future__ import annotations

import argparse
import copy
import json
import os
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from core import Block, Blockchain, HASH_PATTERN, Record, SCHEMA_VERSION

BLOCK_FIELDS = {"schema_version", "index", "timestamp", "previous_hash", "records", "hash"}
RECORD_FIELDS = {"schema_version", "record_id", "prescription_id", "event_type", "actor_id", "created_at", "document_ref", "document_hash", "record_hash"}

class NodeError(ValueError):
    """An error that forms part of the node protocol."""
    pass


def record_to_dict(record: Record) -> dict:
    return copy.deepcopy(record.to_dict())

def block_to_dict(block: Block) -> dict:
    return {
        "schema_version": block.schema_version,
        "index": block.index,
        "timestamp": block.timestamp,
        "previous_hash": block.previous_hash,
        "records": [record_to_dict(record) for record in block.records],
        "hash": block.hash,
    }

def _require_exact_fields(value: object, fields: set[str], entity: str) -> dict:
    if not isinstance(value, dict):
        raise NodeError(f"INVALID_{entity}: объект должен быть JSON-объектом")
    actual = set(value)
    if actual != fields:
        raise NodeError(f"INVALID_{entity}: неверный набор полей")
    return value

def record_from_dict(value: object) -> Record:
    value = _require_exact_fields(value, RECORD_FIELDS, "RECORD")
    try:
        record = Record(
            record_id=value["record_id"], prescription_id=value["prescription_id"],
            event_type=value["event_type"], actor_id=value["actor_id"],
            created_at=value["created_at"], document_ref=value["document_ref"],
            document_hash=value["document_hash"], record_hash=value["record_hash"]
        )
        record.validate()
        return record
    except ValueError as e:
        raise NodeError(str(e))

def block_from_dict(value: object) -> Block:
    value = _require_exact_fields(value, BLOCK_FIELDS, "BLOCK")
    if value["schema_version"] != SCHEMA_VERSION:
        raise NodeError("UNSUPPORTED_SCHEMA_VERSION")
    try:
        records = [record_from_dict(r) for r in value["records"]]
        block = Block(
            index=value["index"], timestamp=value["timestamp"],
            previous_hash=value["previous_hash"], records=records, hash_val=value["hash"]
        )
        block.validate()
        return block
    except ValueError as e:
        if "HASH_MISMATCH" in str(e):
            raise NodeError("INVALID_BLOCK_HASH")
        raise NodeError(str(e))


class ConsensusManager:
    def __init__(self, node_id: str, storage_dir: Path, total_nodes: int):
        self.node_id = node_id
        self.total_nodes = total_nodes
        self.state_file = storage_dir / "consensus_state.json"
        self.state = "IDLE"
        self.candidate = None
        self.votes = {}
        self._last_vote_start = 0
        self.load()

    def save(self):
        payload = {"state": self.state, "candidate": self.candidate, "votes": self.votes}
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(payload), encoding="utf-8")

    def load(self):
        if not self.state_file.exists():
            return
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
            self.state = data.get("state", "IDLE")
            self.candidate = data.get("candidate")
            self.votes = data.get("votes", {})
        except Exception:
            pass

    def start_vote(self, candidate: dict):
        self.state = "VOTING"
        self.candidate = candidate
        self.votes = {}
        self._last_vote_start = time.time()
        self.save()

    def add_vote(self, node_id: str, vote: str):
        self.votes[node_id] = vote
        self.save()

    def check_quorum(self) -> bool:
        confirms = {node for node, vote in self.votes.items() if vote == "confirm"}
        required = (2 * self.total_nodes + 2) // 3
        return self.node_id in confirms and len(confirms) >= required

    def reset(self):
        self.state = "IDLE"
        self.candidate = None
        self.votes = {}
        self.save()


class Node:
    def __init__(self, node_id: str, storage_path: str | Path, is_leader: bool = False, peers: list[str] = None, my_url: str = ""):
        self.node_id = node_id
        self.storage_path = Path(storage_path)
        self.is_leader = is_leader
        self.peers = peers or []
        self.my_url = my_url
        self.offline = False  # демо-режим: нода притворяется отключённой от сети
        self._lock = threading.RLock()
        self.chain = Blockchain()
        self.consensus = ConsensusManager(
            node_id, self.storage_path.parent, total_nodes=1 + len(self.peers)
        )

        if self.storage_path.exists():
            try:
                self.chain.import_json(str(self.storage_path))
            except Exception as e:
                print(f"Ошибка загрузки базы: {e}. Создан новый genesis.")
                self._persist()
        else:
            self._persist()

        self.sync_interval = 2.0
        self._stop_sync = threading.Event()
        self._sync_thread = threading.Thread(target=self._sync_loop, daemon=True)
        self._sync_thread.start()

    def _persist(self) -> None:
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": SCHEMA_VERSION, "blocks": [block_to_dict(b) for b in self.chain.blocks]}
        descriptor, temporary_name = tempfile.mkstemp(prefix=f".{self.storage_path.name}.", suffix=".tmp", dir=self.storage_path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                json.dump(payload, file, ensure_ascii=False, indent=2)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary_name, self.storage_path)
        except Exception:
            try: os.unlink(temporary_name)
            except FileNotFoundError: pass
            raise

    def _sync_loop(self):
        while not self._stop_sync.wait(self.sync_interval):
            if self.offline:
                continue  # отключённая нода сама ни с кем не синхронизируется
            with self._lock:
                if self.consensus.state == "VOTING" and (time.time() - self.consensus._last_vote_start > 5):
                    self.consensus.reset()
                if self.consensus.state != "IDLE":
                    continue
            self.sync_all_peers()

    def sync_all_peers(self):
        for peer in self.peers:
            try:
                self.sync_with_peer(peer, force=True)
            except NodeError:
                pass

    def stop(self):
        self._stop_sync.set()
        self._sync_thread.join(timeout=2)

    def status(self) -> dict:
        with self._lock:
            tip = self.chain.blocks[-1]
            return {
                "node_id": self.node_id, "schema_version": SCHEMA_VERSION,
                "height": tip.index, "last_hash": tip.hash,
                "valid": self.chain.validate_chain()["valid"],
                "is_leader": self.is_leader,
                "consensus_state": self.consensus.state,
                "votes": self.consensus.votes
            }

    def get_block(self, index: int) -> dict:
        with self._lock:
            if 0 <= index < len(self.chain.blocks):
                return block_to_dict(self.chain.blocks[index])
            raise NodeError("BLOCK_NOT_FOUND")

    def create(self, payload: dict | None = None) -> dict:
        payload = payload or {}
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        record = Record(
            record_id=str(uuid.uuid4()), prescription_id=str(uuid.uuid4()),
            event_type="ISSUED", actor_id=str(uuid.uuid4()),
            created_at=now, document_ref=str(uuid.uuid4()), document_hash="a"*64
        )
        with self._lock:
            block = self.chain.add_block([record], now)
            self._persist()
            block_dict = block_to_dict(block)
            
        for peer in self.peers:
            try:
                # Даем пиру команду синхронизироваться с нами
                NodeClient(peer)._request("POST", "/v1/sync", {"peer_url": self.my_url})
            except Exception:
                pass

        return block_dict

    def accept(self, payload: object) -> dict:
        with self._lock:
            try:
                candidate = block_from_dict(payload)
            except NodeError:
                raise
            except ValueError as e:
                raise NodeError(str(e))

            existing_ids = {r.record_id for b in self.chain.blocks for r in b.records}
            for r in candidate.records:
                if r.record_id in existing_ids:
                    raise NodeError("DUPLICATE_RECORD")

            tip = self.chain.blocks[-1]
            
            if candidate.index <= tip.index:
                for b in self.chain.blocks:
                    if b.hash == candidate.hash:
                        return block_to_dict(b)
                raise NodeError("CHAIN_CONFLICT")
                
            if candidate.index != tip.index + 1:
                raise NodeError("INDEX_MISMATCH")
            if candidate.previous_hash != tip.hash:
                raise NodeError("PREVIOUS_HASH_MISMATCH")

            self.chain.blocks.append(copy.deepcopy(candidate))
            self._persist()
            return block_to_dict(candidate)

    def create_record(self, payload: dict) -> dict:
        if not self.is_leader:
            if not self.peers:
                raise NodeError("LEADER_UNAVAILABLE: нет адреса лидера")
            leader_url = self.peers[0]
            try:
                return NodeClient(leader_url)._request("POST", "/v1/records", payload)
            except NodeError as e:
                raise NodeError(f"LEADER_UNAVAILABLE: {e}")

        with self._lock:
            if self.consensus.state == "VOTING":
                raise NodeError("CONSENSUS_BUSY: уже идет голосование")

            now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            record = Record(
                record_id=str(uuid.uuid4()), prescription_id=str(uuid.uuid4()),
                event_type="ISSUED", actor_id=str(uuid.uuid4()),
                created_at=now, document_ref=str(uuid.uuid4()), document_hash="a"*64
            )

            tip = self.chain.blocks[-1]
            candidate_block = Block(index=tip.index + 1, timestamp=now, previous_hash=tip.hash, records=[record])
            candidate_dict = block_to_dict(candidate_block)

            self.consensus.start_vote(candidate_dict)
            self.consensus.add_vote(self.node_id, "confirm")

        for peer in self.peers:
            try: NodeClient(peer).send_propose(candidate_dict, self.my_url)
            except NodeError: pass

        time.sleep(2)

        with self._lock:
            if self.consensus.check_quorum():
                self.chain.blocks.append(candidate_block)
                self._persist()

                for peer in self.peers:
                    threading.Thread(target=self._send_commit_task, args=(peer, candidate_dict), daemon=True).start()

                self.consensus.reset()
                return {"status": "COMMITTED", "block": candidate_dict}
            else:
                self.consensus.reset()
                raise NodeError("QUORUM_NOT_REACHED")

    def _send_commit_task(self, peer: str, block_dict: dict):
        try:
            NodeClient(peer).send_commit(block_dict)
        except NodeError:
            pass

    def receive_candidate(self, candidate_dict: dict, leader_url: str) -> dict:
        with self._lock:
            if self.consensus.state == "VOTING":
                raise NodeError("PENDING_CONFLICT")
            try:
                candidate = block_from_dict(candidate_dict)
                tip = self.chain.blocks[-1]
                if candidate.index != tip.index + 1 or candidate.previous_hash != tip.hash:
                    raise NodeError("PREVIOUS_HASH_MISMATCH")

                self.consensus.start_vote(candidate_dict)
                self.consensus.add_vote(self.node_id, "confirm")
            except Exception as e:
                if leader_url:
                    try: NodeClient(leader_url).send_vote(self.node_id, "reject")
                    except: pass
                raise NodeError(f"INVALID_CANDIDATE: {e}")

        try:
            NodeClient(leader_url).send_vote(self.node_id, "confirm")
        except Exception:
            pass

        return {"status": "PROPOSED", "vote": "confirm"}

    def receive_commit(self, candidate_dict: dict) -> dict:
        with self._lock:
            try:
                candidate = block_from_dict(candidate_dict)
            except ValueError as e:
                raise NodeError(str(e))
            
            existing_ids = {r.record_id for b in self.chain.blocks for r in b.records}
            for r in candidate.records:
                if r.record_id in existing_ids:
                    raise NodeError("DUPLICATE_RECORD")

            tip = self.chain.blocks[-1]
            if candidate.index <= tip.index:
                return {"status": "COMMITTED"}
                
            if candidate.index != tip.index + 1:
                raise NodeError("INDEX_MISMATCH")
            if candidate.previous_hash != tip.hash:
                raise NodeError("PREVIOUS_HASH_MISMATCH")

            self.chain.blocks.append(candidate)
            self._persist()
            self.consensus.reset()
            return {"status": "COMMITTED"}

    def receive_vote(self, node_id: str, vote: str) -> dict:
        with self._lock:
            if self.consensus.state != "VOTING":
                return {"status": "IGNORED"}
            self.consensus.add_vote(node_id, vote)
            return {"status": "ACCEPTED"}

    def sync_with_peer(self, peer_url: str, force: bool = False) -> dict:
        # Сетевые запросы выполняются БЕЗ блокировки ноды: иначе две ноды, синхронизирующиеся
        # друг с другом, ждут замки друг друга, и обе перестают отвечать на запросы.
        # Замок берётся только на короткое чтение и применение блока.
        client = NodeClient(peer_url)
        try:
            peer_status = client.status()
            peer_height = peer_status["height"]
            with self._lock:
                my_height = self.chain.blocks[-1].index

            if peer_height <= my_height:
                return {"status": "ALREADY_SYNCED", "height": my_height}

            for i in range(my_height + 1, peer_height + 1):
                block_data = client.pull_block(i)
                with self._lock:
                    if force:
                        tip = self.chain.blocks[-1]
                        if i == tip.index + 1:
                            self.chain.blocks.append(block_from_dict(block_data))
                            self._persist()
                    else:
                        self.accept(block_data)

            with self._lock:
                return {"status": "SYNCED", "new_height": self.chain.blocks[-1].index}
        except NodeError as e:
            raise NodeError(f"SYNC_FAILED: {e}")


    def set_offline(self, offline: bool) -> dict:
        """Демонстрация отказа: отключённая нода не отвечает, не голосует, не принимает блоки
        и не синхронизируется сама. При возвращении в сеть догоняет пропущенные блоки (CONS-10)."""
        self.offline = bool(offline)
        if not self.is_leader:
            with self._lock:
                self.consensus.reset()  # сбрасываем незавершённое голосование
        result = {"offline": self.offline}
        if not self.offline:
            result["sync"] = "NO_PEER_AVAILABLE"
            for peer in self.peers:
                try:
                    result["sync"] = self.sync_with_peer(peer, force=True)["status"]
                    break
                except (NodeError, ValueError):
                    continue
        return result


class NodeClient:
    def __init__(self, base_url: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(self, method: str, path: str, body: object | None = None) -> dict:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = Request(self.base_url + path, data=data, method=method, headers={"Content-Type": "application/json"} if data else {})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise NodeError(f"HTTP_{exc.code}")
        except Exception:
            raise NodeError("PEER_UNAVAILABLE")

    def status(self) -> dict:
        return self._request("GET", "/v1/node")
        
    def pull_block(self, index: int) -> dict:
        return self._request("GET", f"/v1/blocks/{index}")["block"]

    def send_propose(self, block_dict: dict, leader_url: str):
        self._request("POST", "/v1/consensus/propose", {"block": block_dict, "leader_url": leader_url})

    def send_vote(self, node_id: str, vote: str):
        self._request("POST", "/v1/consensus/vote", {"node_id": node_id, "vote": vote})

    def send_commit(self, block_dict: dict):
        self._request("POST", "/v1/consensus/commit", block_dict)


def make_http_server(node: Node, host: str = "127.0.0.1", port: int = 8000) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None: return

        def _send(self, status: HTTPStatus, payload: dict) -> None:
            try:
                encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(encoded)
            except (ConnectionAbortedError, BrokenPipeError):
                pass

        def _send_html(self, html: bytes) -> None:
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            except (ConnectionAbortedError, BrokenPipeError):
                pass

        def _read_json(self) -> object:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0: raise NodeError("INVALID_REQUEST")
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self) -> None:
            try:
                if node.offline:
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "NODE_OFFLINE"})
                    return
                if self.path == "/":
                    ui_path = Path(__file__).resolve().parent / "index.html"
                    self._send_html(ui_path.read_bytes())
                    return
                if self.path in ("/v1/node", "/v1/consensus/status", "/v1/chain/status"):
                    self._send(HTTPStatus.OK, node.status())
                    return
                if self.path.startswith("/v1/blocks/"):
                    index = int(self.path.split("/")[-1])
                    self._send(HTTPStatus.OK, {"block": node.get_block(index)})
                    return
                self._send(HTTPStatus.NOT_FOUND, {"error": "ROUTE_NOT_FOUND"})
            except (ValueError, NodeError) as exc:
                self._send(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except Exception as exc:
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_POST(self) -> None:
            try:
                body = self._read_json()
                if self.path == "/v1/admin/offline":  # только для демонстрации
                    if not isinstance(body, dict):
                        raise NodeError("INVALID_REQUEST")
                    self._send(HTTPStatus.OK, node.set_offline(bool(body.get("offline"))))
                    return
                if node.offline:
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "NODE_OFFLINE"})
                    return
                if self.path == "/v1/blocks":
                    self._send(HTTPStatus.CREATED, {"accepted": True, "block": node.accept(body)})
                    return
                if self.path == "/v1/blocks/create":
                    self._send(HTTPStatus.CREATED, {"block": node.create(body)})
                    return
                if self.path == "/v1/records":
                    self._send(HTTPStatus.CREATED, node.create_record(body))
                    return
                if self.path == "/v1/consensus/propose":
                    self._send(HTTPStatus.OK, node.receive_candidate(body["block"], body.get("leader_url")))
                    return
                if self.path == "/v1/consensus/vote":
                    self._send(HTTPStatus.OK, node.receive_vote(body["node_id"], body["vote"]))
                    return
                if self.path == "/v1/consensus/commit":
                    self._send(HTTPStatus.OK, node.receive_commit(body))
                    return
                if self.path == "/v1/sync":
                    self._send(HTTPStatus.OK, node.sync_with_peer(body["peer_url"]))
                    return
                self._send(HTTPStatus.NOT_FOUND, {"error": "ROUTE_NOT_FOUND"})
            except (NodeError, ValueError) as exc:
                self._send(HTTPStatus.UNPROCESSABLE_ENTITY, {"accepted": False, "error": str(exc)})

    return ThreadingHTTPServer((host, port), Handler)

def main() -> None:
    parser = argparse.ArgumentParser(description="Sprint-5 Consensus Node")
    parser.add_argument("--node-id", required=True)
    parser.add_argument("--storage", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--is-leader", action="store_true")
    parser.add_argument("--peers", default="")
    args = parser.parse_args()

    peers_list = [p.strip() for p in args.peers.split(",") if p.strip()]
    my_url = f"http://{args.host}:{args.port}"

    node = Node(args.node_id, args.storage, is_leader=args.is_leader, peers=peers_list, my_url=my_url)
    server = make_http_server(node, args.host, args.port)

    print(f"[{args.node_id}] Запущен на {my_url} | Лидер: {args.is_leader}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        node.stop()
        server.server_close()

if __name__ == "__main__":
    main()
