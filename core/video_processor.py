import base64
from pathlib import Path
from typing import List, Tuple
import cv2

from config import KEYFRAMES_DIR, KEYFRAME_MAX_DIMENSION

class VideoProcessorService:
    """Service for OpenCV video file inspection and keyframe image extraction."""

    @staticmethod
    def get_video_metadata(video_path: Path) -> Tuple[float, int, float]:
        """Returns (fps, frame_count, duration_seconds)."""
        cap = cv2.VideoCapture(str(video_path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        duration_sec = round(total_frames / fps, 2) if total_frames > 0 else 0.0
        cap.release()
        return fps, total_frames, duration_sec

    @staticmethod
    def extract_keyframes(video_path: Path, num_frames_requested: int) -> Tuple[List[Tuple[float, str]], List[str], float]:
        """
        Extracts keyframes from video, saves thumbnail images, and returns:
        (base64_frames, web_paths, duration_seconds)
        """
        cap = cv2.VideoCapture(str(video_path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        duration_sec = round(total_frames / fps, 2) if total_frames > 0 else 0.0

        if total_frames <= 0:
            cap.release()
            raise ValueError("Could not read frames from video file.")

        # Determine frame count adaptively or explicitly
        if num_frames_requested <= 0:
            # Adaptive mode: 1 frame per second (min 5, max 60)
            num_frames = max(5, min(int(duration_sec), 60))
        else:
            num_frames = max(2, min(num_frames_requested, 60))

        step = max(1, total_frames // num_frames)

        base64_frames = []
        web_paths = []
        video_prefix = video_path.stem

        for i in range(num_frames):
            frame_idx = min(i * step, total_frames - 1)
            timestamp_sec = round(frame_idx / fps, 1)

            cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
            ret, frame = cap.read()
            if not ret:
                continue

            # Save full thumbnail to disk
            thumb_filename = f"{video_prefix}_frame_{i+1}.jpg"
            thumb_path = KEYFRAMES_DIR / thumb_filename
            cv2.imwrite(str(thumb_path), frame)
            web_paths.append(f"/static/keyframes/{thumb_filename}")

            # Resize frame for API token optimization
            h, w = frame.shape[:2]
            max_dim = KEYFRAME_MAX_DIMENSION
            if max(h, w) > max_dim:
                scale = max_dim / max(h, w)
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)))

            # JPEG Base64 encoding
            _, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            b64_str = base64.b64encode(buffer).decode('utf-8')
            base64_frames.append((timestamp_sec, b64_str))

        cap.release()
        return base64_frames, web_paths, duration_sec

    @staticmethod
    def detect_shots(video_path: Path, cut_threshold: float = 0.45, min_shot_sec: float = 0.4) -> Tuple[List[Tuple[int, int]], float, int]:
        """
        Finds hard cuts by comparing HSV colour histograms of consecutive frames.
        Returns ([(start_frame, end_frame), ...], fps, total_frames).
        """
        cap = cv2.VideoCapture(str(video_path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total_frames <= 0:
            cap.release()
            raise ValueError("Could not read frames from video file.")

        min_len = max(1, int(min_shot_sec * fps))
        cuts = [0]
        prev_hist = None
        idx = 0
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            small = cv2.resize(frame, (160, 90))
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], None, [32, 32], [0, 180, 0, 256])
            cv2.normalize(hist, hist)
            if prev_hist is not None:
                dist = cv2.compareHist(prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA)
                if dist > cut_threshold and idx - cuts[-1] >= min_len:
                    cuts.append(idx)
            prev_hist = hist
            idx += 1
        cap.release()

        last = max(idx, 1)
        bounds = cuts + [last]
        shots = [(bounds[i], bounds[i + 1] - 1) for i in range(len(bounds) - 1) if bounds[i + 1] > bounds[i]]
        return shots, fps, last

    @staticmethod
    def extract_shot_keyframes(video_path: Path, max_shots: int = 60) -> Tuple[List[Tuple[float, str]], List[str], float]:
        """
        Splits the video into its edited shots and saves one keyframe (the middle
        frame) per shot. Same return shape as extract_keyframes.
        """
        shots, fps, total_frames = VideoProcessorService.detect_shots(video_path)
        duration_sec = round(total_frames / fps, 2)
        if len(shots) > max_shots:
            step = len(shots) / max_shots
            shots = [shots[int(i * step)] for i in range(max_shots)]

        # Read sequentially and grab each shot's middle frame (seeking is
        # unreliable on many mp4s and can land in the wrong shot).
        wanted = {(s + e) // 2: (n, s, e) for n, (s, e) in enumerate(shots, 1)}
        grabbed = {}
        cap = cv2.VideoCapture(str(video_path))
        idx = 0
        while len(grabbed) < len(wanted):
            ret, frame = cap.read()
            if not ret:
                break
            if idx in wanted:
                grabbed[idx] = frame
            idx += 1
        cap.release()

        base64_frames, web_paths = [], []
        video_prefix = video_path.stem
        for mid in sorted(grabbed):
            n, start, end = wanted[mid]
            frame = grabbed[mid]
            t_start, t_end = round(start / fps, 2), round((end + 1) / fps, 2)
            thumb_filename = f"{video_prefix}_shot_{n:02d}_{t_start:.2f}-{t_end:.2f}s.jpg"
            cv2.imwrite(str(KEYFRAMES_DIR / thumb_filename), frame)
            web_paths.append(f"/static/keyframes/{thumb_filename}")

            h, w = frame.shape[:2]
            if max(h, w) > KEYFRAME_MAX_DIMENSION:
                scale = KEYFRAME_MAX_DIMENSION / max(h, w)
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)))
            _, buffer = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
            base64_frames.append((round(mid / fps, 1), base64.b64encode(buffer).decode('utf-8')))
        return base64_frames, web_paths, duration_sec
