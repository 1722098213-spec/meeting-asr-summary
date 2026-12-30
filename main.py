import os
import subprocess
import time
import json
import base64
from datetime import datetime
from flask import Flask, request, jsonify, render_template
from flask_socketio import SocketIO
from http import HTTPStatus
import dashscope
from dashscope.audio.asr import Recognition, RecognitionCallback, RecognitionResult
from openai import OpenAI

app = Flask(__name__)
socketio = SocketIO(app, cors_allowed_origins="*")

# -------- 配置区 --------
def _load_env(path=".env"):
    """读取同目录下的 .env 配置；已存在的系统环境变量优先"""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env()

DASHSCOPE_API_KEY = os.getenv("DASHSCOPE_API_KEY", "")
if not DASHSCOPE_API_KEY:
    raise RuntimeError(
        "未配置 DASHSCOPE_API_KEY：请在项目根目录创建 .env 文件，写入 "
        "DASHSCOPE_API_KEY=sk-你的密钥（不要提交到 GitHub）"
    )

dashscope.api_key = DASHSCOPE_API_KEY

client = OpenAI(
    api_key=DASHSCOPE_API_KEY,
    base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
    timeout=120
)

TEMP_DIR = "./tmp_audio"
HISTORY_FILE = "./history.json"
MAX_HISTORY = 50
MAX_FILE_SIZE = 50 * 1024 * 1024
ALLOWED_EXT = ["mp3", "wav", "m4a", "aac", "flac"]

os.makedirs(TEMP_DIR, exist_ok=True)

if not os.path.exists(HISTORY_FILE):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump([], f)

# 保存每个连接的ASR实例
asr_sessions = {}


class RealtimeAsrCallback(RecognitionCallback):
    """Fun-ASR-Realtime 实时识别回调"""

    def __init__(self, sid):
        self.sid = sid
        self.final_text = ""

    def on_open(self):
        print(f"[ASR] 连接已打开: {self.sid}")

    def on_close(self):
        print(f"[ASR] 连接已关闭: {self.sid}")

    def on_complete(self):
        print(f"[ASR] 识别完成: {self.sid}")
        socketio.emit("asr_completed", {"full_text": self.final_text}, room=self.sid)

    def on_error(self, message):
        err_msg = getattr(message, "message", str(message))
        print(f"[ASR] 识别错误: {err_msg}")
        socketio.emit("asr_error", {"msg": err_msg}, room=self.sid)

    def on_event(self, result: RecognitionResult):
        try:
            sentence = result.get_sentence()
            if not isinstance(sentence, dict) or "text" not in sentence:
                return

            text = sentence.get("text", "")
            is_end = RecognitionResult.is_sentence_end(sentence)

            if is_end:
                self.final_text += text
                socketio.emit(
                    "asr_result",
                    {"type": "final", "text": text, "full": self.final_text},
                    room=self.sid
                )
            else:
                socketio.emit(
                    "asr_result",
                    {"type": "partial", "text": text},
                    room=self.sid
                )
        except Exception as e:
            print("[ASR] 回调处理异常:", e)


# -------- 工具函数 --------
def allowed_file(filename):
    ext = filename.rsplit(".", 1)[-1].lower()
    return ext in ALLOWED_EXT

def convert_audio(input_path, output_path):
    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-ar", "16000", "-ac", "1", "-f", "wav",
        output_path
    ]
    subprocess.run(cmd, capture_output=True)
    return os.path.exists(output_path)

def get_audio_duration(audio_path):
    try:
        cmd = [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            audio_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
        return round(float(result.stdout.strip()), 2)
    except:
        return 0

def speech_to_text(wav_path):
    recognition = Recognition(
        model="fun-asr-realtime",
        format='wav',
        sample_rate=16000,
        callback=None
    )
    result = recognition.call(wav_path)
    if result.status_code == HTTPStatus.OK:
        sentence_list = result.get_sentence()
        full_text = ""
        for item in sentence_list:
            if isinstance(item, dict):
                full_text += item.get("text", "")
            else:
                full_text += str(item)
        return full_text
    else:
        print("识别失败：", result.message)
        return ""

def clean_text(text):
    return text.replace("\n", "").replace("  ", " ").strip()

def generate_summary_and_todos(text, length_level="normal"):
    length_config = {
        "short": {"max_tokens": 200, "desc": "高度精简，只保留核心结论"},
        "normal": {"max_tokens": 450, "desc": "常规详略，覆盖主要内容"},
        "long": {"max_tokens": 900, "desc": "详细展开，保留讨论细节"}
    }
    cfg = length_config.get(length_level, length_config["normal"])

    prompt = f"""你是专业会议助理，请处理下面的会议文本，严格按以下格式输出：
【会议主题】
10字以内，概括本次会议核心议题。
【会议摘要】
{cfg['desc']}，分点清晰。
【待办事项】
逐条提取任务、负责人、截止时间，格式为：- 任务内容 | 负责人：xxx | 截止：xxx；没有明确信息则标注“未指定”。

会议原文：
{text}"""

    resp = client.chat.completions.create(
        model="qwen3.8-flash",
        messages=[{"role": "user", "content": prompt}],
        max_tokens=cfg["max_tokens"] + 50,
        temperature=0.3
    )
    content = resp.choices[0].message.content

    topic = "未命名会议"
    summary = ""
    todos = []

    if "【会议主题】" in content and "【会议摘要】" in content:
        parts = content.split("【会议摘要】")
        topic = parts[0].replace("【会议主题】", "").strip()
        rest = parts[1]
        if "【待办事项】" in rest:
            sum_part, todo_part = rest.split("【待办事项】")
            summary = sum_part.strip()
            for line in todo_part.strip().split("\n"):
                line = line.strip()
                if line.startswith("-") or (line and line[0].isdigit() and "." in line[:3]):
                    todos.append(line.lstrip("- 1234567890.").strip())
        else:
            summary = rest.strip()
    else:
        summary = content

    return topic, summary, todos

def save_history(record):
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        history = json.load(f)
    history.insert(0, record)
    if len(history) > MAX_HISTORY:
        history = history[:MAX_HISTORY]
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)

# -------- 普通HTTP路由 --------
@app.route('/')
def index():
    return render_template("index.html")

@app.route("/upload", methods=["POST"])
def upload():
    total_start = time.time()
    if "audio" not in request.files:
        return jsonify({"code": 400, "msg": "没有上传音频文件"}), 400
    file = request.files["audio"]
    length_level = request.form.get("length", "normal")
    if file.filename == "":
        return jsonify({"code": 400, "msg": "文件名为空"}), 400
    if not allowed_file(file.filename):
        return jsonify({"code": 400, "msg": "不支持的音频格式"}), 400
    raw_path = os.path.join(TEMP_DIR, file.filename)
    wav_path = os.path.join(TEMP_DIR, "out_16k.wav")
    file.save(raw_path)
    if os.path.getsize(raw_path) > MAX_FILE_SIZE:
        os.remove(raw_path)
        return jsonify({"code": 400, "msg": "文件过大，最大支持50MB"}), 400
    try:
        audio_duration = get_audio_duration(raw_path)
        t0 = time.time()
        ok = convert_audio(raw_path, wav_path)
        transcode_time = round(time.time() - t0, 2)
        if not ok:
            return jsonify({"code":500, "msg":"音频转码失败"}),500
        t1 = time.time()
        raw_text = speech_to_text(wav_path)
        asr_time = round(time.time() - t1, 2)
        if not raw_text:
            return jsonify({"code":500, "msg":"识别结果为空"}),500
        clean_txt = clean_text(raw_text)
        t2 = time.time()
        topic, summary, todos = generate_summary_and_todos(clean_txt, length_level)
        summary_time = round(time.time() - t2, 2)
        total_time = round(time.time() - total_start, 2)
        stats = {
            "audio_duration": audio_duration,
            "transcode_time": transcode_time,
            "asr_time": asr_time,
            "summary_time": summary_time,
            "total_time": total_time
        }
        record = {
            "id": int(time.time()),
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "topic": topic,
            "filename": file.filename,
            "transcript": clean_txt,
            "summary": summary,
            "todos": todos,
            "stats": stats
        }
        save_history(record)
        return jsonify({
            "code": 200,
            "transcript": clean_txt,
            "summary": summary,
            "todos": todos,
            "stats": stats,
            "topic": topic
        })
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"code":500, "msg": str(e)}),500
    finally:
        if os.path.exists(raw_path):
            os.remove(raw_path)
        if os.path.exists(wav_path):
            os.remove(wav_path)

@app.route("/api/regenerate", methods=["POST"])
def regenerate():
    data = request.get_json()
    transcript = data.get("transcript", "")
    length_level = data.get("length", "normal")
    if not transcript:
        return jsonify({"code":400, "msg":"转写文本不能为空"}),400

    try:
        t2 = time.time()
        topic, summary, todos = generate_summary_and_todos(transcript, length_level)
        summary_time = round(time.time() - t2, 2)
        return jsonify({
            "code": 200,
            "topic": topic,
            "summary": summary,
            "todos": todos,
            "summary_time": summary_time
        })
    except Exception as e:
        return jsonify({"code":500, "msg": str(e)}),500

@app.route("/api/history", methods=["GET"])
def get_history():
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        history = json.load(f)
    return jsonify({"code": 200, "data": history})

@app.route("/api/history/delete", methods=["POST"])
def delete_history():
    data = request.get_json()
    record_id = data.get("id")
    if not record_id:
        return jsonify({"code":400, "msg":"缺少记录ID"}),400

    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        history = json.load(f)
    new_history = [item for item in history if item["id"] != record_id]
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(new_history, f, ensure_ascii=False, indent=2)
    return jsonify({"code":200, "msg":"删除成功"})

@app.route("/api/history/clear", methods=["POST"])
def clear_history():
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump([], f)
    return jsonify({"code":200, "msg":"已清空全部历史"})

@app.route("/api/history/save_live", methods=["POST"])
def save_live_history():
    """保存麦克风实时录音生成的会议记录"""
    data = request.get_json() or {}
    transcript = (data.get("transcript") or "").strip()
    if not transcript:
        return jsonify({"code": 400, "msg": "转写文本为空，无法保存"}), 400

    record = {
        "id": int(time.time() * 1000),
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "topic": data.get("topic") or "实时录音会议",
        "filename": data.get("filename") or "麦克风实时录音",
        "transcript": transcript,
        "summary": data.get("summary", ""),
        "todos": data.get("todos", []),
        "stats": data.get("stats", {})
    }
    save_history(record)
    return jsonify({"code": 200, "msg": "保存成功", "id": record["id"]})

# -------- WebSocket 实时录音路由 --------
@socketio.on('start_asr')
def handle_start():
    """开始实时识别"""
    sid = request.sid
    try:
        callback = RealtimeAsrCallback(sid)
        recognition = Recognition(
            model="fun-asr-realtime",
            format="pcm",
            sample_rate=16000,
            semantic_punctuation_enabled=False,
            callback=callback
        )
        recognition.start()
        asr_sessions[sid] = {
            "recognition": recognition,
            "callback": callback
        }
        socketio.emit("asr_started", {}, room=sid)
    except Exception as e:
        import traceback
        traceback.print_exc()
        socketio.emit("asr_error", {"msg": str(e)}, room=sid)

@socketio.on('audio_chunk')
def handle_audio(data):
    """接收前端音频分片，转发给ASR"""
    session = asr_sessions.get(request.sid)
    if not session or not data:
        return
    try:
        pcm_data = base64.b64decode(data)
        session["recognition"].send_audio_frame(pcm_data)
    except Exception as e:
        print("[ASR] 发送音频帧失败:", e)

@socketio.on('stop_asr')
def handle_stop():
    """停止识别"""
    sid = request.sid
    session = asr_sessions.pop(sid, None)
    if session:
        try:
            session["recognition"].stop()
        except Exception as e:
            print("[ASR] stop异常（可忽略）:", e)
    socketio.emit("asr_stopped", {}, room=sid)

@socketio.on('disconnect')
def handle_disconnect():
    """客户端断开，清理资源"""
    sid = request.sid
    session = asr_sessions.pop(sid, None)
    if session:
        try:
            session["recognition"].stop()
        except Exception:
            pass

# -------- 启动 --------
if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=5000, debug=True, allow_unsafe_werkzeug=True)
