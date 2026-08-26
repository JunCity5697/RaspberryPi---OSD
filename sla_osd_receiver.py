import subprocess
import threading
import time
import signal


# ============================================================
# CONFIG
# ============================================================

VIDEO_PORT = 15004

# 0.0.0.0 listens on all network interfaces.
PC_ETH_IP = "0.0.0.0"

FFPLAY = "ffplay"

AUTO_RESTART = True
RESTART_DELAY = 1.0


# ============================================================
# GLOBAL
# ============================================================

is_running = True
player_proc = None
player_lock = threading.Lock()


# ============================================================
# SIGNAL
# ============================================================

def handle_signal(sig, frame):
    global is_running

    print("\n[SYSTEM] Stop requested")

    is_running = False


# ============================================================
# FFPLAY COMMAND
# ============================================================

def build_ffplay_command():

    url = (
        f"udp://@:{VIDEO_PORT}"
        f"?localaddr={PC_ETH_IP}"
        f"&fifo_size=1000000"
        f"&overrun_nonfatal=1"
    )

    cmd = [
        FFPLAY,

        "-hide_banner",
        "-loglevel", "warning",

        # Low-latency input options
        "-fflags", "nobuffer+flush_packets",
        "-flags", "low_delay",

        # Drop delayed frames instead of accumulating latency
        "-framedrop",

        # Keep processing incoming packets
        "-infbuf",

        # Minimize stream analysis delay
        "-analyzeduration", "0",
        "-probesize", "32",

        # Use external clock
        "-sync", "ext",

        # Reset timestamps
        "-vf", "setpts=PTS-STARTPTS",

        # Raspberry Pi output container
        "-f", "mpegts",

        url,
    ]

    return cmd


# ============================================================
# VIDEO PLAYER
# ============================================================

def start_video_player():
    global player_proc

    cmd = build_ffplay_command()

    print(
        f"[VIDEO] Waiting for UDP stream "
        f"on port {VIDEO_PORT}"
    )

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )

        with player_lock:
            player_proc = proc

        print(
            f"[VIDEO] ffplay started "
            f"(PID={proc.pid})"
        )

        return proc

    except FileNotFoundError:
        print(
            "[ERROR] ffplay was not found. "
            "Install FFmpeg or add it to PATH."
        )

        return None

    except Exception as e:
        print(
            f"[VIDEO] Failed to start ffplay: {e}"
        )

        return None


# ============================================================
# VIDEO SUPERVISOR
# ============================================================

def video_supervisor():
    global player_proc

    while is_running:

        proc = start_video_player()

        if proc is None:

            if not AUTO_RESTART:
                return

            time.sleep(RESTART_DELAY)
            continue

        while is_running:

            return_code = proc.poll()

            if return_code is not None:
                break

            time.sleep(0.5)

        if not is_running:
            break

        print(
            f"[VIDEO] ffplay stopped "
            f"(code={proc.returncode})"
        )

        if not AUTO_RESTART:
            break

        print(
            f"[VIDEO] Restarting in "
            f"{RESTART_DELAY:.1f} seconds..."
        )

        time.sleep(RESTART_DELAY)


# ============================================================
# STATUS
# ============================================================

def status_worker():

    while is_running:

        with player_lock:

            proc = player_proc

            alive = (
                proc is not None
                and proc.poll() is None
            )

        if alive:
            print(
                f"[STATUS] VIDEO OK | "
                f"UDP PORT={VIDEO_PORT}"
            )

        else:
            print(
                "[STATUS] Waiting for video..."
            )

        time.sleep(5)


# ============================================================
# STOP PLAYER
# ============================================================

def stop_video_player():
    global player_proc

    with player_lock:
        proc = player_proc

    if proc is None:
        return

    if proc.poll() is None:

        print(
            "[VIDEO] Closing ffplay..."
        )

        try:
            proc.terminate()
            proc.wait(timeout=2)

        except subprocess.TimeoutExpired:

            try:
                proc.kill()
            except Exception:
                pass

        except Exception:
            pass


# ============================================================
# MAIN
# ============================================================

def main():
    global is_running

    signal.signal(
        signal.SIGINT,
        handle_signal
    )

    try:
        signal.signal(
            signal.SIGTERM,
            handle_signal
        )
    except Exception:
        pass

    print("=" * 60)
    print("SLA OSD VIDEO RECEIVER")
    print("=" * 60)

    print(
        f"UDP PORT : {VIDEO_PORT}"
    )

    print(
        f"BIND IP  : {PC_ETH_IP}"
    )

    print(
        "FORMAT   : H.264 / MPEG-TS / UDP"
    )

    print(
        "Ctrl+C to stop"
    )

    print("=" * 60)

    video_thread = threading.Thread(
        target=video_supervisor,
        daemon=True
    )

    status_thread = threading.Thread(
        target=status_worker,
        daemon=True
    )

    video_thread.start()
    status_thread.start()

    try:

        while is_running:
            time.sleep(0.2)

    except KeyboardInterrupt:
        is_running = False

    finally:

        is_running = False

        stop_video_player()

        print(
            "[SYSTEM] Complete"
        )


if __name__ == "__main__":
    main()