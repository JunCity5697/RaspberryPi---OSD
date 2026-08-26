#!/usr/bin/env python3

import cv2
import serial
import threading
import configparser
import subprocess
import signal
import time
import struct

CONFIG_FILE_PATH = "/etc/sla_osd.conf"

is_running = True


# ============================================================
# SIGNAL
# ============================================================

def handle_signal(sig, frame):
    global is_running
    is_running = False


# ============================================================
# CONFIG
# ============================================================

def load_config(path):
    config = configparser.ConfigParser()
    files = config.read(path)

    if not files:
        raise RuntimeError(f"Config file not found: {path}")

    return config


def parse_bgr(text, fallback=(255, 255, 255)):
    try:
        values = [int(x.strip()) for x in text.split(",")]

        if len(values) != 3:
            return fallback

        return tuple(max(0, min(255, value)) for value in values)

    except Exception:
        return fallback


# ============================================================
# CAMERA SOURCES
# ============================================================

class PiCamera2FrameSource:
    def __init__(self, width, height, fps, debug=False):
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.debug = bool(debug)

        self.picam2 = None
        self.lock = threading.Lock()
        self.latest = None
        self.frame_id = 0
        self.thread = None

    def start(self):
        try:
            from picamera2 import Picamera2
        except ImportError as e:
            raise RuntimeError(
                "Picamera2 is not installed. "
                "Install python3-picamera2 or use backend=opencv."
            ) from e

        print("[CAMERA] Using PiCamera2 (MIPI CSI)")

        self.picam2 = Picamera2()

        # Keep this configuration identical to the previously tested
        # marker-landing project as much as possible.
        camera_config = self.picam2.create_video_configuration(
            main={"size": (self.width, self.height)}
        )

        self.picam2.configure(camera_config)

        try:
            self.picam2.set_controls(
                {
                    "FrameRate": float(self.fps),
                }
            )
        except Exception as e:
            if self.debug:
                print(f"[PICAM2] FrameRate control warning: {e}")

        self.picam2.start()

        if self.debug:
            print(
                f"[PICAM2] Requested "
                f"{self.width}x{self.height} @ {self.fps} fps"
            )

        self.thread = threading.Thread(
            target=self._worker,
            daemon=True,
        )
        self.thread.start()

    def _worker(self):
        global is_running

        while is_running:
            try:
                frame = self.picam2.capture_array("main")

                if frame is None or frame.size == 0:
                    time.sleep(0.001)
                    continue

                # Same conversion used in the earlier marker project.
                frame = cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)

                with self.lock:
                    self.latest = frame
                    self.frame_id += 1

            except Exception as e:
                if self.debug:
                    print(f"[PICAM2] Capture error: {e}")
                time.sleep(0.005)

    def get_latest(self):
        with self.lock:
            if self.latest is None:
                return None, self.frame_id

            return self.latest.copy(), self.frame_id

    def stop(self):
        if self.picam2 is not None:
            try:
                self.picam2.stop()
            except Exception:
                pass

        self.picam2 = None


class OpenCVFrameSource:
    def __init__(
        self,
        device,
        width,
        height,
        fps,
        pixfmt="MJPG",
        buffersize=1,
        debug=False,
    ):
        self.device = device
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.pixfmt = str(pixfmt)
        self.buffersize = int(buffersize)
        self.debug = bool(debug)

        self.cap = None
        self.lock = threading.Lock()
        self.latest = None
        self.frame_id = 0
        self.thread = None

    def start(self):
        print(f"[CAMERA] Using OpenCV USB camera: {self.device}")

        self.cap = cv2.VideoCapture(
            self.device,
            cv2.CAP_V4L2,
        )

        if not self.cap.isOpened():
            raise RuntimeError(f"Failed to open camera: {self.device}")

        try:
            fourcc = cv2.VideoWriter_fourcc(*self.pixfmt)
            self.cap.set(cv2.CAP_PROP_FOURCC, fourcc)
        except Exception:
            pass

        try:
            if self.buffersize > 0:
                self.cap.set(
                    cv2.CAP_PROP_BUFFERSIZE,
                    self.buffersize,
                )
        except Exception:
            pass

        self.cap.set(
            cv2.CAP_PROP_FRAME_WIDTH,
            self.width,
        )
        self.cap.set(
            cv2.CAP_PROP_FRAME_HEIGHT,
            self.height,
        )
        self.cap.set(
            cv2.CAP_PROP_FPS,
            float(self.fps),
        )

        if self.debug:
            actual_w = self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)
            actual_h = self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
            actual_fps = self.cap.get(cv2.CAP_PROP_FPS)

            print(
                f"[CAMERA] Actual "
                f"{actual_w:.0f}x{actual_h:.0f} "
                f"@ {actual_fps:.1f} fps"
            )

        self.thread = threading.Thread(
            target=self._worker,
            daemon=True,
        )
        self.thread.start()

    def _worker(self):
        global is_running

        while is_running:
            ret, frame = self.cap.read()

            if not ret or frame is None:
                time.sleep(0.005)
                continue

            with self.lock:
                self.latest = frame
                self.frame_id += 1

    def get_latest(self):
        with self.lock:
            if self.latest is None:
                return None, self.frame_id

            return self.latest.copy(), self.frame_id

    def stop(self):
        if self.cap is not None:
            try:
                self.cap.release()
            except Exception:
                pass

        self.cap = None


def create_frame_source(config):
    backend = config.get(
        "Camera",
        "backend",
        fallback="opencv",
    ).strip().lower()

    width = config.getint(
        "Camera",
        "width",
        fallback=1280,
    )
    height = config.getint(
        "Camera",
        "height",
        fallback=720,
    )
    fps = config.getint(
        "Camera",
        "fps",
        fallback=20,
    )
    debug = config.getboolean(
        "Camera",
        "debug",
        fallback=True,
    )

    if backend == "picamera2":
        return PiCamera2FrameSource(
            width=width,
            height=height,
            fps=fps,
            debug=debug,
        )

    if backend == "opencv":
        device = config.get(
            "Camera",
            "device",
            fallback="/dev/video8",
        ).strip()
        pixfmt = config.get(
            "Camera",
            "pixfmt",
            fallback="YUYV",
        ).strip()
        buffersize = config.getint(
            "Camera",
            "opencv_buffersize",
            fallback=1,
        )

        return OpenCVFrameSource(
            device=device,
            width=width,
            height=height,
            fps=fps,
            pixfmt=pixfmt,
            buffersize=buffersize,
            debug=debug,
        )

    raise RuntimeError(
        f"Unsupported camera backend: {backend}. "
        f"Use picamera2 or opencv."
    )


# ============================================================
# FFmpeg UDP STREAMER
# ============================================================

class FFMpegUdpStreamer:
    def __init__(
        self,
        width,
        height,
        fps,
        bitrate,
        dest_ip,
        dest_port,
        preset="ultrafast",
        keyint=None,
        min_keyint=None,
        low_latency=True,
    ):
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.bitrate = int(bitrate)

        self.dest_ip = dest_ip
        self.dest_port = int(dest_port)
        self.preset = preset

        self.keyint = (
            int(keyint)
            if keyint is not None
            else self.fps
        )
        self.min_keyint = (
            int(min_keyint)
            if min_keyint is not None
            else self.keyint
        )

        self.low_latency = bool(low_latency)

        self.proc = None
        self.lock = threading.Lock()
        self.latest_frame = None
        self.has_frame = threading.Event()
        self.writer_thread = None
        self.dropped = 0

    def start(self):
        out_url = (
            f"udp://{self.dest_ip}:"
            f"{self.dest_port}"
            f"?pkt_size=1316"
        )

        x264_params = (
            f"keyint={self.keyint}:"
            f"min-keyint={self.min_keyint}:"
            f"scenecut=-1:"
            f"repeat-headers=1"
        )

        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "warning",
        ]

        if self.low_latency:
            cmd += [
                "-fflags",
                "nobuffer",
                "-flags",
                "low_delay",
            ]

        cmd += [
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgr24",
            "-s",
            f"{self.width}x{self.height}",
            "-r",
            str(self.fps),
            "-i",
            "pipe:0",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            self.preset,
            "-tune",
            "zerolatency",
            "-x264-params",
            x264_params,
            "-b:v",
            str(self.bitrate),
            "-maxrate",
            str(self.bitrate),
            "-bufsize",
            str(self.bitrate),
            "-f",
            "mpegts",
            out_url,
        ]

        print(
            f"[STREAM] "
            f"{self.dest_ip}:{self.dest_port} "
            f"{self.width}x{self.height}@{self.fps}"
        )

        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
        )

        self.writer_thread = threading.Thread(
            target=self._writer,
            daemon=True,
        )
        self.writer_thread.start()

    def _writer(self):
        global is_running

        while (
            is_running
            and self.proc
            and self.proc.poll() is None
        ):
            self.has_frame.wait(timeout=0.5)
            self.has_frame.clear()

            with self.lock:
                frame = self.latest_frame
                self.latest_frame = None

            if frame is None:
                continue

            try:
                self.proc.stdin.write(
                    frame.tobytes()
                )
            except Exception:
                time.sleep(0.01)

    def write(self, frame):
        if (
            not self.proc
            or self.proc.poll() is not None
        ):
            return

        with self.lock:
            if self.latest_frame is not None:
                self.dropped += 1

            self.latest_frame = frame

        self.has_frame.set()

    def stop(self):
        self.has_frame.set()

        if (
            self.proc
            and self.proc.poll() is None
        ):
            try:
                self.proc.terminate()
            except Exception:
                pass

        if self.writer_thread:
            try:
                self.writer_thread.join(timeout=0.5)
            except Exception:
                pass


# ============================================================
# SLA HELPERS
# ============================================================

def u16le(data, offset):
    if offset + 2 > len(data):
        return 0

    return struct.unpack_from(
        "<H",
        data,
        offset,
    )[0]


def extract_text(data):
    if not data:
        return ""

    # Last byte is CRC.
    payload = data[:-1]

    if b"\x00" in payload:
        payload = payload.split(
            b"\x00",
            1,
        )[0]

    return payload.decode(
        "ascii",
        errors="ignore",
    )


def sla_color_to_bgr(color_byte):
    """
    SightLine color encoding used by the FC stores the foreground color
    in the upper nibble and the background color in the lower nibble.

    0  White
    1  Black
    2  Light Gray
    3  Gray
    4  Dark Gray
    5  Light Blue
    6  Blue
    7  Dark Blue
    8  Light Green
    9  Green
    10 Dark Green
    11 Red
    12 Orange
    13 Yellow
    14 Transparent
    15 Automatic
    """
    foreground = (int(color_byte) >> 4) & 0x0F

    colors = {
        0:  (255, 255, 255),
        1:  (0, 0, 0),
        2:  (211, 211, 211),
        3:  (128, 128, 128),
        4:  (64, 64, 64),
        5:  (255, 180, 120),
        6:  (255, 0, 0),
        7:  (128, 0, 0),
        8:  (144, 238, 144),
        9:  (0, 255, 0),
        10: (0, 128, 0),
        11: (0, 0, 255),
        12: (0, 165, 255),
        13: (0, 255, 255),
        14: (255, 255, 255),
        15: (255, 255, 255),
    }

    return colors.get(
        foreground,
        (255, 255, 255),
    )


# ============================================================
# SLA OBJECT STORAGE
# ============================================================

class SLAObjectManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.objects = {}

    def update(self, obj):
        if obj is None:
            return

        key = (
            obj["protocol"],
            obj["id"],
        )

        with self.lock:
            # Current FC behavior:
            # Action 0 = hidden
            # Action 1 = visible/update
            if obj["action"] == 0:
                self.objects.pop(
                    key,
                    None,
                )

            elif obj["action"] == 1:
                self.objects[key] = obj

    def get_objects(self):
        with self.lock:
            return list(
                self.objects.values()
            )


# ============================================================
# 0x3B DRAWOBJECT PARSER
# ============================================================

def parse_draw_object(packet):
    if len(packet) < 8:
        return None

    obj = {
        "protocol": 0x3B,
        "id": packet[4],
        "action": packet[5],
        "property": packet[6],
        "type": packet[7],
    }

    obj_type = packet[7]

    # Line
    if (
        obj_type == 0x02
        and len(packet) >= 18
    ):
        obj["x1"] = u16le(packet, 8)
        obj["y1"] = u16le(packet, 10)
        obj["x2"] = u16le(packet, 12)
        obj["y2"] = u16le(packet, 14)
        obj["color"] = packet[16]

    # Text
    elif (
        obj_type == 0x06
        and len(packet) >= 18
    ):
        obj["x"] = u16le(packet, 8)
        obj["y"] = u16le(packet, 10)

        obj["size_x"] = packet[12]
        obj["size_y"] = packet[13]

        obj["text_param_a"] = packet[14]
        obj["text_param_b"] = packet[15]

        obj["color"] = packet[16]

        obj["text"] = extract_text(
            packet[17:]
        )

    return obj


# ============================================================
# 0x9C DRAWOVERLAY PARSER
# ============================================================

def parse_draw_overlay(packet):
    if len(packet) < 9:
        return None

    obj = {
        "protocol": 0x9C,
        "camera": packet[4],
        "id": packet[5],
        "action": packet[6],
        "property": packet[7],
        "type": packet[8],
    }

    if len(packet) >= 18:
        obj["a"] = u16le(packet, 9)
        obj["b"] = u16le(packet, 11)
        obj["c"] = u16le(packet, 13)
        obj["d"] = u16le(packet, 15)
        obj["color"] = packet[17]

    return obj


# ============================================================
# SLA UART RECEIVER
# ============================================================

class SLAReceiver:
    HEADER = b"\x51\xAC"

    def __init__(
        self,
        port,
        baudrate,
        timeout,
        object_manager,
        debug=False,
    ):
        self.port = port
        self.baudrate = int(baudrate)
        self.timeout = float(timeout)
        self.manager = object_manager
        self.debug = bool(debug)

        self.ser = None
        self.thread = None

    def start(self):
        self.ser = serial.Serial(
            self.port,
            self.baudrate,
            timeout=self.timeout,
        )

        print(
            f"[SLA] Connected "
            f"{self.port} @ {self.baudrate}"
        )

        self.thread = threading.Thread(
            target=self._worker,
            daemon=True,
        )

        self.thread.start()

    def _worker(self):
        global is_running

        buffer = bytearray()

        while is_running:
            try:
                data = self.ser.read(
                    self.ser.in_waiting or 1
                )

            except Exception as e:
                print(
                    f"[SLA SERIAL ERROR] {e}"
                )
                time.sleep(0.2)
                continue

            if not data:
                continue

            buffer.extend(data)

            while True:
                header_index = buffer.find(
                    self.HEADER
                )

                if header_index < 0:
                    if (
                        buffer
                        and buffer[-1] == 0x51
                    ):
                        buffer[:] = buffer[-1:]
                    else:
                        buffer.clear()

                    break

                if header_index > 0:
                    del buffer[:header_index]

                if len(buffer) < 4:
                    break

                length_byte = buffer[2]

                # Verified from the FC packets:
                # total packet size = length byte + 3
                packet_size = length_byte + 3

                if (
                    packet_size < 4
                    or packet_size > 512
                ):
                    del buffer[0]
                    continue

                if len(buffer) < packet_size:
                    break

                packet = bytes(
                    buffer[:packet_size]
                )

                del buffer[:packet_size]

                msg_id = packet[3]

                if msg_id == 0x3B:
                    obj = parse_draw_object(
                        packet
                    )
                    self.manager.update(obj)

                elif msg_id == 0x9C:
                    obj = parse_draw_overlay(
                        packet
                    )
                    self.manager.update(obj)

                if (
                    self.debug
                    and msg_id in (0x3B, 0x9C)
                ):
                    print(
                        f"[SLA] "
                        f"MSG=0x{msg_id:02X} "
                        f"LEN={len(packet)}"
                    )

    def stop(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass


# ============================================================
# OSD RENDERER
# ============================================================

class SLAOSDRenderer:
    def __init__(self, config):
        self.base_width = config.getint(
            "OSD",
            "base_width",
            fallback=1280,
        )
        self.base_height = config.getint(
            "OSD",
            "base_height",
            fallback=720,
        )

        self.x_offset = config.getint(
            "OSD",
            "x_offset",
            fallback=0,
        )
        self.y_offset = config.getint(
            "OSD",
            "y_offset",
            fallback=0,
        )

        self.text_x_offset = config.getint(
            "OSD",
            "text_x_offset",
            fallback=0,
        )
        self.text_y_offset = config.getint(
            "OSD",
            "text_y_offset",
            fallback=0,
        )

        self.line_x_offset = config.getint(
            "OSD",
            "line_x_offset",
            fallback=0,
        )
        self.line_y_offset = config.getint(
            "OSD",
            "line_y_offset",
            fallback=0,
        )

        # The original SightLine text size is not directly equal to an
        # OpenCV font scale. This factor can be tuned from the config file.
        self.text_scale_factor = config.getfloat(
            "OSD",
            "text_scale_factor",
            fallback=100.0,
        )

        self.text_thickness = config.getint(
            "OSD",
            "text_thickness",
            fallback=1,
        )

        self.line_thickness = config.getint(
            "OSD",
            "line_thickness",
            fallback=2,
        )

        self.use_sla_colors = config.getboolean(
            "OSD",
            "use_sla_colors",
            fallback=True,
        )

        self.text_color = parse_bgr(
            config.get(
                "OSD",
                "text_color_bgr",
                fallback="0,255,255",
            )
        )

        self.line_color = parse_bgr(
            config.get(
                "OSD",
                "line_color_bgr",
                fallback="0,255,0",
            )
        )

        self.overlay_color = parse_bgr(
            config.get(
                "OSD",
                "overlay_color_bgr",
                fallback="0,255,0",
            )
        )

    def get_scale(self, frame):
        frame_height, frame_width = frame.shape[:2]

        sx = (
            frame_width
            / float(self.base_width)
        )
        sy = (
            frame_height
            / float(self.base_height)
        )

        return sx, sy

    def scale_point(
        self,
        x,
        y,
        frame,
        extra_x=0,
        extra_y=0,
    ):
        sx, sy = self.get_scale(frame)

        px = int(
            (x + self.x_offset + extra_x)
            * sx
        )
        py = int(
            (y + self.y_offset + extra_y)
            * sy
        )

        return px, py

    def object_color(
        self,
        obj,
        fallback,
    ):
        if self.use_sla_colors:
            return sla_color_to_bgr(
                obj.get("color", 0xDE)
            )

        return fallback

    def draw(self, frame, objects):
        for obj in objects:
            try:
                if obj["protocol"] == 0x3B:
                    self.draw_3b(
                        frame,
                        obj,
                    )

                elif obj["protocol"] == 0x9C:
                    self.draw_9c(
                        frame,
                        obj,
                    )

            except Exception as e:
                print(
                    f"[OSD DRAW ERROR] {e}"
                )

        return frame

    def draw_3b(self, frame, obj):
        obj_type = obj["type"]

        # ----------------------------------------------------
        # LINE
        # ----------------------------------------------------

        if obj_type == 0x02:
            x1, y1 = self.scale_point(
                obj.get("x1", 0),
                obj.get("y1", 0),
                frame,
                self.line_x_offset,
                self.line_y_offset,
            )

            x2, y2 = self.scale_point(
                obj.get("x2", 0),
                obj.get("y2", 0),
                frame,
                self.line_x_offset,
                self.line_y_offset,
            )

            color = self.object_color(
                obj,
                self.line_color,
            )

            sx, sy = self.get_scale(frame)
            resolution_scale = min(sx, sy)

            thickness = max(
                1,
                int(
                    round(
                        self.line_thickness
                        * max(
                            resolution_scale,
                            0.5,
                        )
                    )
                ),
            )

            cv2.line(
                frame,
                (x1, y1),
                (x2, y2),
                color,
                thickness,
                cv2.LINE_AA,
            )

        # ----------------------------------------------------
        # TEXT
        # ----------------------------------------------------

        elif obj_type == 0x06:
            text = obj.get(
                "text",
                "",
            )

            if not text:
                return

            frame_h, frame_w = frame.shape[:2]

            x, y_top = self.scale_point(
                obj.get("x", 0),
                obj.get("y", 0),
                frame,
                self.text_x_offset,
                self.text_y_offset,
            )

            sx, sy = self.get_scale(frame)
            resolution_scale = min(sx, sy)

            sla_size = obj.get(
                "size_y",
                39,
            )

            base_font_scale = (
                float(sla_size)
                / float(self.text_scale_factor)
            )

            font_scale = (
                base_font_scale
                * resolution_scale
            )

            font_scale = max(
                0.10,
                min(
                    2.0,
                    font_scale,
                ),
            )

            thickness = max(
                1,
                int(
                    round(
                        self.text_thickness
                        * max(
                            resolution_scale,
                            0.5,
                        )
                    )
                ),
            )

            color = self.object_color(
                obj,
                self.text_color,
            )

            (text_w, text_h), baseline = cv2.getTextSize(
                text,
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                thickness,
            )

            # SightLine coordinates behave like a top-left text position.
            # OpenCV putText() expects a baseline, so convert Y accordingly.
            y = y_top + text_h

            x = max(
                0,
                min(
                    frame_w - 1,
                    x,
                ),
            )

            y = max(
                text_h,
                min(
                    max(
                        text_h,
                        frame_h - baseline - 1,
                    ),
                    y,
                ),
            )

            cv2.putText(
                frame,
                text,
                (x, y),
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                color,
                thickness,
                cv2.LINE_AA,
            )

    def draw_9c(self, frame, obj):
        obj_type = obj["type"]

        a = obj.get("a", 0)
        b = obj.get("b", 0)
        c = obj.get("c", 0)
        d = obj.get("d", 0)

        color = self.object_color(
            obj,
            self.overlay_color,
        )

        sx, sy = self.get_scale(frame)
        resolution_scale = min(sx, sy)

        thickness = max(
            1,
            int(
                round(
                    self.line_thickness
                    * max(
                        resolution_scale,
                        0.5,
                    )
                )
            ),
        )

        # Circle
        if obj_type == 0:
            x, y = self.scale_point(
                a,
                b,
                frame,
            )

            radius = int(
                c
                * sx
            )

            radius = max(
                1,
                radius,
            )

            cv2.circle(
                frame,
                (x, y),
                radius,
                color,
                thickness,
                cv2.LINE_AA,
            )

        # Rectangle
        elif obj_type == 1:
            x1, y1 = self.scale_point(
                a,
                b,
                frame,
            )
            x2, y2 = self.scale_point(
                c,
                d,
                frame,
            )

            cv2.rectangle(
                frame,
                (x1, y1),
                (x2, y2),
                color,
                thickness,
            )

        # Line
        elif obj_type == 2:
            x1, y1 = self.scale_point(
                a,
                b,
                frame,
            )
            x2, y2 = self.scale_point(
                c,
                d,
                frame,
            )

            cv2.line(
                frame,
                (x1, y1),
                (x2, y2),
                color,
                thickness,
                cv2.LINE_AA,
            )


# ============================================================
# MAIN
# ============================================================

def main():
    global is_running

    signal.signal(
        signal.SIGINT,
        handle_signal,
    )

    signal.signal(
        signal.SIGTERM,
        handle_signal,
    )

    config = load_config(
        CONFIG_FILE_PATH
    )

    width = config.getint(
        "Camera",
        "width",
        fallback=1280,
    )
    height = config.getint(
        "Camera",
        "height",
        fallback=720,
    )
    fps = config.getint(
        "Camera",
        "fps",
        fallback=20,
    )

    dest_ip = config.get(
        "Stream",
        "dest_ip",
    )
    dest_port = config.getint(
        "Stream",
        "dest_port",
    )
    bitrate = config.getint(
        "Stream",
        "bitrate",
        fallback=2000000,
    )
    preset = config.get(
        "Stream",
        "preset",
        fallback="ultrafast",
    )
    keyint = config.getint(
        "Stream",
        "keyint",
        fallback=fps,
    )
    min_keyint = config.getint(
        "Stream",
        "min_keyint",
        fallback=keyint,
    )
    low_latency = config.getboolean(
        "Stream",
        "ffmpeg_lowlats",
        fallback=True,
    )

    serial_port = config.get(
        "Serial",
        "port",
        fallback="/dev/serial0",
    )
    baudrate = config.getint(
        "Serial",
        "baudrate",
        fallback=115200,
    )
    timeout = config.getfloat(
        "Serial",
        "timeout",
        fallback=0.1,
    )
    serial_debug = config.getboolean(
        "Serial",
        "debug",
        fallback=False,
    )

    camera = create_frame_source(
        config
    )

    manager = SLAObjectManager()

    receiver = SLAReceiver(
        serial_port,
        baudrate,
        timeout,
        manager,
        debug=serial_debug,
    )

    renderer = SLAOSDRenderer(
        config
    )

    streamer = FFMpegUdpStreamer(
        width,
        height,
        fps,
        bitrate,
        dest_ip,
        dest_port,
        preset=preset,
        keyint=keyint,
        min_keyint=min_keyint,
        low_latency=low_latency,
    )

    camera.start()
    receiver.start()
    streamer.start()

    print(
        "[INFO] SLA OSD Streamer started"
    )

    last_frame_id = -1
    fps_count = 0
    fps_start = time.perf_counter()

    try:
        while is_running:
            frame, frame_id = (
                camera.get_latest()
            )

            if (
                frame is None
                or frame_id == last_frame_id
            ):
                time.sleep(0.001)
                continue

            last_frame_id = frame_id

            if (
                frame.shape[1] != width
                or frame.shape[0] != height
            ):
                frame = cv2.resize(
                    frame,
                    (width, height),
                    interpolation=cv2.INTER_LINEAR,
                )

            frame = renderer.draw(
                frame,
                manager.get_objects(),
            )

            streamer.write(frame)

            fps_count += 1
            now = time.perf_counter()

            if now - fps_start >= 5.0:
                fps_actual = (
                    fps_count
                    / (now - fps_start)
                )

                active_objects = len(
                    manager.get_objects()
                )

                print(
                    f"[FPS] "
                    f"{fps_actual:.1f} "
                    f"| OSD={active_objects} "
                    f"| DROP={streamer.dropped}"
                )

                fps_count = 0
                fps_start = now

    except Exception as e:
        print(
            f"[MAIN ERROR] {e}"
        )

    finally:
        is_running = False

        receiver.stop()
        streamer.stop()
        camera.stop()

        print(
            "[INFO] Exit"
        )


if __name__ == "__main__":
    main()