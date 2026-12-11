from flask import Flask, request, jsonify, render_template, session, redirect, url_for
import functools
import os
import time
import time as time_module
from datetime import datetime
import requests
import pymysql
import csv
from io import StringIO
from flask import Response
DB_PASSWORD = os.environ.get('DB_PASSWORD', '')
DB_HOST = os.environ.get('DB_HOST', '127.0.0.1')
DB_PORT = int(os.environ.get('DB_PORT', 3306))
WXPUSHER_TOKEN = os.environ.get('WXPUSHER_TOKEN', '')
WXPUSHER_UID = os.environ.get('WXPUSHER_UID', '')
AGNES_KEY = os.environ.get('AGNES_API_KEY', '')
app = Flask(__name__)
app.config['JSON_AS_ASCII'] = False
# 如果环境变量没配，就随机生成一串密钥
app.secret_key = os.environ.get('FLASK_SECRET_KEY') or os.urandom(32)

LOGIN_PASSWORD = os.environ.get('DASHBOARD_PASSWORD', '')

# 核心安全拦截：没配密码直接死给你看，绝不裸奔
if not LOGIN_PASSWORD:
    raise SystemExit("【启动失败】DASHBOARD_PASSWORD 未设置，拒绝以空密码启动！")
    


def get_db_connection():
    try:
        conn = pymysql.connect(
            host=DB_HOST,
            port=DB_PORT,
            user='root',
            password=DB_PASSWORD,
            database='monitor'
        )
        return conn
    except Exception as e:
        # 打印人话警告，方便在黑框框里排障
        print(f"【警告】数据库连接失败！错误原因: {e}")
        # 把异常原样抛出，让 Flask 知道这里出事了
        raise e

# 读取 /proc/loadavg，返回 1/5/15 分钟平均负载
def get_cpu_load():
    with open('/proc/loadavg', 'r') as f:
        data = f.read().split()
        return data[0] + ' ' + data[1] + ' ' + data[2]

# 读取 /proc/meminfo，返回总内存和可用内存
def get_memory_info():
    with open('/proc/meminfo', 'r') as f:
        lines = f.readlines()
        total = "0"
        available = "0"
        for line in lines:
            if 'MemTotal' in line:
                total = line.split()[1]
            if 'MemAvailable' in line:
                available = line.split()[1]
        return total, available

# 执行 df -h /，返回根分区使用率
def get_disk_usage():
    with os.popen('df -h /') as result:
        lines = result.readlines()
        parts = lines[1].split()
        return parts[4]

# 调用 wttr.in，返回指定城市的温度、天气、湿度
def get_weather(city):
    url = f"https://wttr.in/{city}?format=j1"
    response = requests.get(url)
    data = response.json()
    current = data["current_condition"][0]
    temp = current["temp_C"]
    weather = current["weatherDesc"][0]["value"]
    humidity = current["humidity"]
    return temp, weather, humidity

# 把一次采集的数据写入 MyLite
def save_to_db(timestamp, cpu, total, available, disk):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO monitor_history (timestamp, cpu, memory_total, memory_available, disk_usage)
        VALUES (%s, %s, %s, %s, %s)
    ''', (timestamp, cpu, total, available, disk))
    conn.commit()
    conn.close()
# 通过 WxPusher 推送告警到微信
def send_alert(title, content):
    url = "https://wxpusher.zjiecode.com/api/send/message"
    payload = {
        "appToken": WXPUSHER_TOKEN,
        "content": content,
        "summary": title,
        "contentType": 1,
        "uids": [WXPUSHER_UID]
    }
    try:
        resp = requests.post(url, json=payload, verify=False, timeout=10)
        print(f"[告警推送] {resp.json()}")
    except Exception as e:
        print(f"[告警推送失败] {e}")

# 装饰器，给函数加一层“检查”
def login_required(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get('logged_in'):
            return redirect('/login')
        return f(*args, **kwargs)
    return wrapper

# 记录上次推送时间，避免重复刷屏
last_alert_time = {}

def check_alerts(cpu_1min,mem_percent, disk_percent):
    """检查各项指标是否超阈值，超了就发告警"""
    global last_alert_time
    now = time_module.time()

        # ---------- CPU ----------
    try:
        cpu_value = float(cpu_1min)
    except:
        cpu_value = 0

    if cpu_value > 1.5:
        last = last_alert_time.get('cpu', 0)
        if now - last > 1800:
            send_alert("CPU 告警", f"CPU 负载过高：{cpu_value}")
            save_alert_to_db("cpu", f"CPU 负载过高：{cpu_value}")
            last_alert_time['cpu'] = now

    # ---------- 内存 ----------
    if mem_percent > 90:
        last = last_alert_time.get('memory', 0)
        if now - last > 1800:
            send_alert("内存告警", f"内存使用率过高：{mem_percent}%")
            save_alert_to_db("memory", f"内存使用率过高：{mem_percent}%")
            last_alert_time['memory'] = now

    # ---------- 磁盘 ----------
    try:
        disk_value = int(disk_percent.strip('%'))
    except:
        disk_value = 0

    if disk_value > 90:
        last = last_alert_time.get('disk', 0)
        if now - last > 1800:
            send_alert("磁盘告警", f"磁盘使用率过高：{disk_percent}")
            save_alert_to_db("disk", f"磁盘使用率过高：{disk_percent}")
            last_alert_time['disk'] = now
#登录页
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        pwd = request.form.get('password', '')
        if pwd == LOGIN_PASSWORD:
            session['logged_in'] = True
            return redirect('/dashboard')
        return render_template('login.html', error='密码错误')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect('/login')

# /export：导出最近 100 条监控记录为 CSV
@app.route('/export')
@login_required
def export_csv():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT timestamp, cpu, memory_total, memory_available, disk_usage FROM monitor_history ORDER BY id DESC LIMIT 100')
    rows = cursor.fetchall()
    conn.close()

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['时间', 'CPU负载', '内存总量', '可用内存', '磁盘使用率'])
    for row in rows:
        writer.writerow(row)

    response = Response(output.getvalue(), mimetype='text/csv')
    response.headers['Content-Disposition'] = 'attachment; filename=monitor_history.csv'
    return response

# /dashboard：渲染监控面板页面，显示真实数据
@app.route('/dashboard')
@login_required
def dashboard():
    cpu = get_cpu_load()
    total, available = get_memory_info()
    disk = get_disk_usage()

    # CPU 只取 1 分钟负载（第一个数字）
    cpu_1min = cpu.split()[0]

    # 内存使用率 = (总量 - 可用) / 总量 × 100
    mem_used_percent = round((int(total) - int(available)) / int(total) * 100, 1)
    # 查询最近 10 条历史记录
    conn = get_db_connection() 
    cursor = conn.cursor()
    cursor.execute('SELECT timestamp, cpu FROM monitor_history ORDER BY id DESC LIMIT 10')
    rows = cursor.fetchall()
    # 查询最近 10 条告警记录
    cursor.execute('SELECT timestamp, alert_type, message FROM alert_history ORDER BY id DESC LIMIT 10')
    alert_rows = cursor.fetchall()
    conn.close()

    # 把数据整理成两个列表，方便传给页面
    times = []
    cpus = []
    for row in rows:
        times.append(row[0])
        cpus.append(row[1].split()[0])   # 只取 1 分钟负载
      
    # 把告警数据整理成字典列表
    alerts = []
    for row in alert_rows:
        alerts.append({
            "time": row[0],
            "type": row[1],
            "message": row[2]
        })
    return render_template('index.html',
                       cpu=cpu_1min,
                       memory=mem_used_percent,
                       disk=disk,
                       times=times,
                       cpus=cpus,
                       alerts=alerts)
# 根路由
@app.route('/')
def root():
    return '访问 /report 查看简报'

# /report：采集数据，写入数据库，返回 JSON
@app.route('/report')
def report():
    city = "平顶山"
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    cpu = get_cpu_load()
    total, available = get_memory_info()
    disk = get_disk_usage()
    temp, weather, humidity = get_weather(city)
    save_to_db(timestamp, cpu, total, available, disk)
    # 检查是否需要告警
    cpu_1min = cpu.split()[0]
    mem_percent = round((int(total) - int(available)) / int(total) * 100, 1)
    check_alerts(cpu_1min, mem_percent, disk)
    return jsonify({
        "time": timestamp,
        "cpu": cpu,
        "memory_total": total,
        "memory_available": available,
        "disk_usage": disk,
        "city": city,
        "temperature": temp,
        "weather": weather,
        "humidity": humidity
    })

# /analyze：调用 Agnes AI 分析系统状态
@app.route('/analyze')
def analyze():
    cpu = get_cpu_load()
    total, available = get_memory_info()
    disk = get_disk_usage()
    prompt = f"当前服务器状态：CPU负载 {cpu}，内存总量 {total}KB，可用内存 {available}KB，磁盘使用率 {disk}。请用一句话分析系统是否正常，如果不正常可能是什么原因。"
    url = "https://apihub.agnes-ai.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {AGNES_KEY}",
        "Content-Type": "application/json"
    }
    body = {
        "model": "agnes-2.5-flash",
        "messages": [{"role": "user", "content": prompt}]
    }
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=30)
        result = resp.json()
        ai_reply = result["choices"][0]["message"]["content"]
    except Exception as e:
        ai_reply = f"AI 分析失败: {e}"
    return jsonify({
        "cpu": cpu,
        "memory_total": total,
        "memory_available": available,
        "disk_usage": disk,
        "ai_analysis": ai_reply
    })

# /history：查询最近 10 条历史记录
@app.route('/history')
def history():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT timestamp, cpu, memory_total, memory_available, disk_usage FROM monitor_history ORDER BY id DESC LIMIT 10')
    rows = cursor.fetchall()
    conn.close()
    data = []
    for row in rows:
        data.append({
            "time": row[0],
            "cpu": row[1],
            "memory_total": row[2],
            "memory_available": row[3],
            "disk_usage": row[4]
        })
    return jsonify(data)

# /weather?city=城市名：查询指定城市天气
@app.route('/weather')
def get_weather_api():
    city = request.args.get('city')
    if not city:
        return {"error": "请提供城市名，例如 /weather?city=北京"}
    temp, weather, humidity = get_weather(city)
    return {
        "city": city,
        "temperature": temp,
        "weather": weather,
        "humidity": humidity
    }

# /now：返回当前时间
@app.route('/now')
def get_current_time():
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    return {"time": now}
# /test_alert：测试告警推送
@app.route('/test_alert')
def test_alert():
    # 校验 token，防止别人乱刷你的微信
    if request.args.get('token') != os.environ.get('ALERT_TOKEN', ''):
        return {"error": "forbidden"}, 403
    send_alert("测试告警", "这是一条来自监控系统的测试告警")
    return {"status": "已发送，请查看微信"}
# 把告警记录写入数据库
def save_alert_to_db(alert_type, message):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO alert_history (timestamp, alert_type, message)
        VALUES (%s, %s, %s)
    ''', (datetime.now().strftime('%Y-%m-%d %H:%M:%S'), alert_type, message))
    conn.commit()
    conn.close()
if __name__ == "__main__":
    PORT = int(os.environ.get('APP_PORT', 8001))
    # 生产环境强制关 debug，除非环境变量显式指定
    app.run(host='127.0.0.1', port=PORT, debug=os.environ.get('FLASK_DEBUG') == '1')
