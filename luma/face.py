"""Face unlock: local-only enrollment + verification.

Safety design (Oliver was burned by Howdy spamming login):
  * Max 3 face attempts per window, then a cooldown during which the
    helper exits immediately and normal password/PIN auth proceeds.
  * Strict per-attempt timeout; the helper can never hang a login.
  * Fail-through, never fail-open: ANY error (no camera, no model, no
    enrollment, exception) returns "no match" so PAM falls through to
    password. A match is only returned on a positive recognition.
  * Enrollment stores face embeddings only (not photos), in a 0700
    directory with 0600 files under the user's config. Nothing leaves
    the laptop. Deletable from the UI.
  * Basic liveness: two frames must show slight natural movement.
    This raises the bar against a held-up photo but is NOT strong
    anti-spoofing — keep a strong password (see README).

Recognition: OpenCV YuNet detector + SFace recognizer (fp32 ONNX —
the int8 SFace model uses QLinearConv/com.microsoft ops that distro
OpenCV 4.6 DNN cannot run: getLayerData id=-1, seen on Mint/noble;
YuNet 2023mar likewise needs OpenCV >=4.8, so the detector is the
2022mar model that OpenCV 4.6's FaceDetectorYN was built for),
Apache-2.0 via OpenCV Zoo), cosine similarity, threshold 0.363
(the SFace authors' recommended operating point; we use 0.40 to be
a bit stricter for unlock).
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

from .settings import config_dir

MAX_ATTEMPTS = 3
ATTEMPT_WINDOW = 120.0     # seconds
COOLDOWN = 300.0           # seconds after 3 failed attempts
ATTEMPT_TIMEOUT = 6.0      # hard per-attempt deadline
MATCH_THRESHOLD = 0.40     # cosine similarity
DETECT_THRESHOLD = 0.6     # YuNet score; 0.9 was far too strict for old
                           # laptop webcams (enrollment found no face)

MODEL_FILES = {
    # YuNet model format changed with OpenCV 4.8: 2023mar needs >=4.8,
    # 2022mar is what <=4.7 (Mint/noble ships 4.6) understands. Ship
    # both (232 KB) and pick by the installed OpenCV version.
    "detector_old": "face_detection_yunet_2022mar.onnx",
    "detector_new": "face_detection_yunet_2023mar.onnx",
    "recognizer": "face_recognition_sface_2021dec.onnx",
}


def detector_file(cv2_version: str) -> str:
    try:
        parts = tuple(int(x) for x in cv2_version.split(".")[:2])
    except Exception:
        parts = (4, 6)
    return MODEL_FILES["detector_new" if parts >= (4, 8) else "detector_old"]


def face_dir(home: Path | None = None) -> Path:
    if home is not None:
        return Path(home) / ".config" / "luma" / "face"
    return config_dir() / "face"


def model_dir() -> Path:
    env = os.environ.get("LUMA_MODEL_DIR")
    candidates = [Path(env)] if env else []
    candidates += [
        Path(__file__).resolve().parent.parent / "models",
        Path("/usr/share/luma/models"),
        Path("/usr/lib/luma/models"),
    ]
    for c in candidates:
        if (c / MODEL_FILES["recognizer"]).exists():
            return c
    return candidates[0]


def models_available() -> bool:
    d = model_dir()
    return all((d / f).exists() for f in MODEL_FILES.values())


# -- enrollment storage ------------------------------------------------------
def _secure_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    os.chmod(path, 0o600)


def load_enrollment(home: Path | None = None) -> dict:
    path = face_dir(home) / "enrollment.json"
    try:
        return json.loads(path.read_text())
    except Exception:
        return {"slots": {}}


def save_embedding(slot: str, embedding: list[float],
                   home: Path | None = None) -> None:
    data = load_enrollment(home)
    data.setdefault("slots", {})[slot] = {
        "embedding": [float(x) for x in embedding],
        "enrolled_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _secure_write(face_dir(home) / "enrollment.json", data)


def delete_enrollment(home: Path | None = None) -> None:
    for name in ("enrollment.json", "attempts.json"):
        (face_dir(home) / name).unlink(missing_ok=True)


def enrolled_slots(home: Path | None = None) -> list[str]:
    return sorted(load_enrollment(home).get("slots", {}).keys())


# -- attempt limiter ---------------------------------------------------------
class AttemptLimiter:
    """Max MAX_ATTEMPTS attempts per window, then cooldown. Persisted so
    restarting the greeter cannot reset the counter (the Howdy failure)."""

    def __init__(self, home: Path | None = None, now=time.time):
        self.path = face_dir(home) / "attempts.json"
        self.now = now

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except Exception:
            return {"attempts": [], "cooldown_until": 0}

    def check(self) -> tuple[bool, str]:
        data = self._load()
        now = self.now()
        if now < data.get("cooldown_until", 0):
            return False, "cooldown"
        recent = [t for t in data.get("attempts", []) if now - t < ATTEMPT_WINDOW]
        if len(recent) >= MAX_ATTEMPTS:
            return False, "attempt limit reached"
        return True, "ok"

    def record(self, success: bool) -> None:
        data = self._load()
        now = self.now()
        if success:
            data = {"attempts": [], "cooldown_until": 0}
        else:
            recent = [t for t in data.get("attempts", []) if now - t < ATTEMPT_WINDOW]
            recent.append(now)
            data["attempts"] = recent
            if len(recent) >= MAX_ATTEMPTS:
                data["cooldown_until"] = now + COOLDOWN
        try:
            _secure_write(self.path, data)
        except Exception:
            pass


# -- recognition pipeline ----------------------------------------------------
def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def best_match(embedding: list[float], home: Path | None = None) -> tuple[str | None, float]:
    best_slot, best_score = None, -1.0
    for slot, rec in load_enrollment(home).get("slots", {}).items():
        score = cosine(embedding, rec.get("embedding", []))
        if score > best_score:
            best_slot, best_score = slot, score
    return best_slot, best_score


class FaceEngine:
    """YuNet + SFace wrapper. Raises on missing model/OpenCV; callers in
    the auth path catch everything and fail through to password."""

    def __init__(self, detect_threshold: float = DETECT_THRESHOLD):
        import cv2

        self.cv2 = cv2
        d = model_dir()
        self.detector = cv2.FaceDetectorYN.create(
            str(d / detector_file(cv2.__version__)), "", (320, 320),
            detect_threshold, 0.3, 5000)
        self.recognizer = cv2.FaceRecognizerSF.create(
            str(d / MODEL_FILES["recognizer"]), "")

    def self_test(self) -> str:
        """Real forward pass of BOTH models on blank frames.

        Model files merely existing/loading is not enough: the int8
        SFace model loaded fine on OpenCV 4.6 and only exploded at
        feature() time (getLayerData id=-1). Raises RuntimeError with
        a clear message if inference is broken on this OpenCV build.
        """
        import numpy as np

        try:
            self.detector.setInputSize((320, 320))
            self.detector.detect(np.zeros((320, 320, 3), dtype=np.uint8))
            feature = self.recognizer.feature(
                np.zeros((112, 112, 3), dtype=np.uint8))
            flat = [float(x) for x in feature.flatten()]
            if len(flat) != 128 or not all(math.isfinite(x) for x in flat):
                raise RuntimeError(f"unexpected embedding shape {len(flat)}")
        except Exception as exc:
            raise RuntimeError(
                f"face models cannot run on this system's OpenCV "
                f"{getattr(self.cv2, '__version__', '?')} ({exc}). "
                f"Face unlock is unavailable; password/PIN still works."
            ) from exc
        return f"ok (OpenCV {getattr(self.cv2, '__version__', '?')})"

    def embed(self, frame) -> tuple[list[float] | None, list | None]:
        """Return (embedding, face_row) for the largest face, else (None, None).

        Small/soft webcam frames are retried upscaled 2x — YuNet often
        misses faces at 320x240 on old laptop cameras. Landmarks from an
        upscaled detection are scaled back to original coordinates.
        """
        if frame is None:
            return None, None
        h, w = frame.shape[:2]
        attempts = [(frame, 1.0)]
        if max(w, h) < 960:
            attempts.append((self.cv2.resize(frame, (w * 2, h * 2),
                                             interpolation=self.cv2.INTER_CUBIC), 2.0))
        for img, scale in attempts:
            ih, iw = img.shape[:2]
            self.detector.setInputSize((iw, ih))
            _retval, faces = self.detector.detect(img)
            if faces is None or len(faces) == 0:
                continue
            face = max(faces, key=lambda f: f[2] * f[3])  # largest bbox
            aligned = self.recognizer.alignCrop(img, face)
            feature = self.recognizer.feature(aligned)
            row = [float(x) / scale if i < 14 else float(x)
                   for i, x in enumerate(face)]
            return [float(x) for x in feature.flatten()], row
        return None, None


def _run_self_test(engine) -> None:
    """Enrollment/Test-time inference check; clear error, never silent.
    Fake engines in tests may not implement self_test."""
    check = getattr(engine, "self_test", None)
    if check is not None:
        try:
            check()
        except Exception as exc:
            raise ValueError(str(exc)) from exc


def enroll_from_image(slot: str, image_path, engine=None,
                      home: Path | None = None, imread=None) -> list[float]:
    """Enroll one slot from a photo file. Raises ValueError with a
    user-facing reason (unreadable file / no face) — never silent."""
    if imread is None:
        import cv2

        imread = cv2.imread
    frame = imread(str(image_path))
    if frame is None:
        raise ValueError(f"could not read image file: {image_path}")
    engine = engine or FaceEngine()
    _run_self_test(engine)
    embedding, _face = engine.embed(frame)
    if embedding is None:
        raise ValueError(
            "no face found in that photo — pick a clear, front-facing "
            "photo with your face large in the frame and good light")
    save_embedding(slot, embedding, home=home)
    return embedding


def enroll_from_frames(slot: str, frames, engine=None,
                       home: Path | None = None,
                       on_progress=None) -> list[float]:
    """Enroll from an iterable of camera frames, retrying until a face
    is found. `on_progress(tried)` is called per frame for UI feedback."""
    engine = engine or FaceEngine()
    _run_self_test(engine)
    tried = 0
    for frame in frames:
        if frame is None:
            continue
        tried += 1
        if on_progress is not None:
            on_progress(tried)
        embedding, _face = engine.embed(frame)
        if embedding is not None:
            save_embedding(slot, embedding, home=home)
            return embedding
    raise ValueError(
        f"no face found in {tried} camera frames — face the camera, "
        "move closer, and make sure there's light on your face")


def _movement(face_a: list, face_b: list) -> float:
    """Normalised landmark displacement between two detections."""
    if not face_a or not face_b:
        return 0.0
    w = max(face_a[2], 1.0)
    dists = []
    for i in range(4, 14, 2):  # 5 landmarks x,y
        dists.append(math.hypot(face_a[i] - face_b[i], face_a[i + 1] - face_b[i + 1]) / w)
    return sum(dists) / len(dists)


def verify(camera_index: int = 0, home: Path | None = None,
           timeout: float = ATTEMPT_TIMEOUT, require_liveness: bool = True,
           engine: FaceEngine | None = None, capture=None,
           record_attempt: bool = True, run_self_test: bool = False) -> dict:
    """One verification attempt. NEVER raises; never grants on error.

    Returns {"match": bool, "score": float, "slot": str|None, "reason": str}
    `capture` is injectable for tests: callable() -> frame|None.
    """
    result = {"match": False, "score": 0.0, "slot": None, "reason": "no match"}
    limiter = AttemptLimiter(home)
    allowed, why = limiter.check() if record_attempt else (True, "test mode")
    if not allowed:
        result["reason"] = why
        return result
    try:
        if not enrolled_slots(home):
            result["reason"] = "not enrolled"
            return result
        if engine is None:
            if not models_available():
                result["reason"] = "models missing"
                return result
            engine = FaceEngine()
        if run_self_test:
            _run_self_test(engine)

        deadline = time.monotonic() + timeout
        first_face = None
        cam = None
        if capture is None:
            from .camera import Camera

            cam = Camera(camera_index, width=640, height=480)
            if not cam.open():
                result["reason"] = cam.error or "camera unavailable"
                if record_attempt:
                    limiter.record(False)
                return result
            capture = lambda: cam.capture()[0]  # noqa: E731
        try:
            while time.monotonic() < deadline:
                frame = capture()
                if frame is None:
                    result["reason"] = "camera read failed"
                    break
                embedding, face = engine.embed(frame)
                if embedding is None:
                    time.sleep(0.1)
                    continue
                slot, score = best_match(embedding, home)
                result.update(score=round(score, 3), slot=slot)
                if score < MATCH_THRESHOLD:
                    result["reason"] = "face not recognised"
                    time.sleep(0.1)
                    continue
                if require_liveness:
                    if first_face is None:
                        first_face = face
                        time.sleep(0.4)
                        continue
                    move = _movement(first_face, face)
                    if move < 0.002:
                        result["reason"] = "liveness: no movement (photo?)"
                        time.sleep(0.2)
                        continue
                    if move > 0.25:
                        first_face = face  # too jumpy; restart liveness
                        continue
                result["match"] = True
                result["reason"] = "match"
                break
            else:
                if result["reason"] == "no match":
                    result["reason"] = "timeout"
        finally:
            if cam is not None:
                cam.close()
    except Exception as exc:  # fail through to password, never grant
        result = {"match": False, "score": 0.0, "slot": None,
                  "reason": f"error: {exc}"}
    if record_attempt:
        limiter.record(result["match"])
    return result
