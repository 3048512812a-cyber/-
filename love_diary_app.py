"""
恋爱日记 — Flask 后端
共享日记模式：两人共用同一个日记本。

数据库：本地开发用 SQLite，部署时设 DATABASE_URL 自动切换 PostgreSQL。
"""

import os
import uuid
import json as _json
from datetime import datetime
from functools import wraps

from flask import (
    Flask, request, jsonify, session, send_from_directory, g
)

# ==================== 配置 ====================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, 'love_uploads')
DATA_DIR  = os.path.join(BASE_DIR, 'love_data')
DB_PATH   = os.path.join(DATA_DIR, 'diary.db')

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp'}

app = Flask(__name__, static_folder='love_static', static_url_path='')
app.secret_key = os.environ.get('SECRET_KEY', 'love-diary-secret-key-change-me')
app.config['MAX_CONTENT_LENGTH'] = 60 * 1024 * 1024  # 总请求 60MB

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)


# ==================== 数据库抽象层 ====================
# 通过 DATABASE_URL 环境变量判断引擎：
#   不设 / sqlite://...  → SQLite（本地开发）
#   postgresql://...      → PostgreSQL（生产部署）

DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()

# 标记当前使用的引擎
if DATABASE_URL and DATABASE_URL.startswith('postgres'):
    ENGINE = 'postgres'
elif DATABASE_URL and DATABASE_URL.startswith('postgresql'):
    ENGINE = 'postgres'
    DATABASE_URL = DATABASE_URL.replace('postgresql://', 'postgres://', 1)
else:
    ENGINE = 'sqlite'


class DB:
    """
    轻量数据库包装，统一 SQLite / PostgreSQL 的调用差异。
    用法：
        db = DB()
        rows = db.fetchall('SELECT * FROM entries WHERE id=?', (1,))
        new_id = db.insert('INSERT INTO entries (date) VALUES (?)', ('2025-01-01',))
        db.execute('UPDATE entries SET date=? WHERE id=?', ('2025-06-14', 1))
    """

    def __init__(self):
        self._conn = None
        self._cursor = None

    # ---- 内部 ----
    def _get_conn(self):
        """获取当前请求的数据库连接（短连接，每次 new DB() 创建新的）"""
        # 这里不用 Flask g，直接用新连接，避免跨请求共享连接的问题
        if self._conn is None:
            if ENGINE == 'postgres':
                import psycopg2
                import psycopg2.extras
                self._conn = psycopg2.connect(DATABASE_URL)
                self._conn.autocommit = True
            else:
                self._conn = __import__('sqlite3').connect(
                    DB_PATH, detect_types=__import__('sqlite3').PARSE_DECLTYPES
                )
                self._conn.row_factory = __import__('sqlite3').Row
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA foreign_keys=ON")
        return self._conn

    def _adapt_sql(self, sql):
        """把 SQLite 风格的 ? 占位符转成 PostgreSQL 的 %s"""
        if ENGINE == 'postgres':
            return sql.replace('?', '%s')
        return sql

    def _execute(self, sql, params=()):
        conn = self._get_conn()
        adapted = self._adapt_sql(sql)
        cur = conn.cursor()
        cur.execute(adapted, params)
        return cur

    # ---- 公开 API ----
    def fetchone(self, sql, params=()):
        cur = self._execute(sql, params)
        row = cur.fetchone()
        cur.close()
        return row

    def fetchall(self, sql, params=()):
        cur = self._execute(sql, params)
        rows = cur.fetchall()
        cur.close()
        return rows

    def execute(self, sql, params=()):
        """执行写操作，返回受影响行数"""
        cur = self._execute(sql, params)
        if ENGINE == 'sqlite':
            self._get_conn().commit()
        # PostgreSQL autocommit=True 已开启
        rc = cur.rowcount
        cur.close()
        return rc

    def insert(self, sql, params=()):
        """执行 INSERT，返回新插入行的 id"""
        if ENGINE == 'postgres':
            # PostgreSQL: 用 RETURNING id 拿到新 ID
            sql_ret = self._adapt_sql(sql).rstrip(';') + ' RETURNING id'
            cur = self._execute(sql_ret, params)
            row = cur.fetchone()
            cur.close()
            return row[0] if row else None
        else:
            # SQLite: lastrowid
            cur = self._execute(sql, params)
            self._get_conn().commit()
            rid = cur.lastrowid
            cur.close()
            return rid

    def close(self):
        if self._conn:
            self._conn.close()
            self._conn = None

    # 上下文管理器
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


# ==================== 表初始化 ====================
def init_db():
    """建表（兼容 SQLite 和 PostgreSQL）"""
    if ENGINE == 'postgres':
        _init_pg()
    else:
        _init_sqlite()


def _init_sqlite():
    db = DB()
    db.execute('''
        CREATE TABLE IF NOT EXISTS entries (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            date       TEXT    NOT NULL,
            location   TEXT    DEFAULT '',
            text       TEXT    DEFAULT '',
            created_at TEXT    DEFAULT (datetime('now','localtime')),
            updated_at TEXT    DEFAULT (datetime('now','localtime'))
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS photos (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id INTEGER NOT NULL,
            filename TEXT    NOT NULL,
            FOREIGN KEY (entry_id) REFERENCES entries(id) ON DELETE CASCADE
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
    ''')
    db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('anniversary', '')")
    db.close()


def _init_pg():
    db = DB()
    db.execute('''
        CREATE TABLE IF NOT EXISTS entries (
            id         SERIAL PRIMARY KEY,
            date       TEXT    NOT NULL,
            location   TEXT    DEFAULT '',
            text       TEXT    DEFAULT '',
            created_at TIMESTAMPTZ DEFAULT NOW(),
            updated_at TIMESTAMPTZ DEFAULT NOW()
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS photos (
            id       SERIAL PRIMARY KEY,
            entry_id INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            filename TEXT    NOT NULL
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS settings (
            key   TEXT PRIMARY KEY,
            value TEXT
        )
    ''')
    db.execute(
        "INSERT INTO settings (key, value) VALUES ('anniversary', '') "
        "ON CONFLICT (key) DO NOTHING"
    )
    db.close()


# ==================== 鉴权辅助 ====================
def get_setting(key, default=''):
    db = DB()
    row = db.fetchone('SELECT value FROM settings WHERE key=?', (key,))
    db.close()
    return row[0] if row else default


def set_setting(key, value):
    if ENGINE == 'postgres':
        DB().execute(
            'INSERT INTO settings (key, value) VALUES (?, ?) '
            'ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value',
            (key, value)
        ).close()
    else:
        DB().execute(
            'INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)',
            (key, value)
        ).close()


def check_password(pwd):
    stored = get_setting('password', '')
    return stored and stored == pwd


def require_auth(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('authenticated'):
            return jsonify({'error': '请先登录', 'need_login': True}), 401
        return f(*args, **kwargs)
    return decorated


# ==================== 图片处理 ====================
def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def save_photos(entry_id, files):
    """保存上传的图片文件，写入数据库，返回 [{'id':..., 'filename':...}, ...]"""
    saved = []
    db = DB()
    for f in files:
        if f and f.filename and allowed_file(f.filename):
            ext = f.filename.rsplit('.', 1)[1].lower()
            name = f"{uuid.uuid4().hex}.{ext}"
            f.save(os.path.join(UPLOAD_DIR, name))
            pid = db.insert(
                'INSERT INTO photos (entry_id, filename) VALUES (?, ?)',
                (entry_id, name)
            )
            saved.append({'id': pid, 'filename': name})
    db.close()
    return saved


def delete_photos_by_entry(entry_id):
    """删除某条记录的全部图片（文件 + 数据库）"""
    db = DB()
    rows = db.fetchall('SELECT filename FROM photos WHERE entry_id=?', (entry_id,))
    for row in rows:
        path = os.path.join(UPLOAD_DIR, row[0])
        if os.path.exists(path):
            os.remove(path)
    db.execute('DELETE FROM photos WHERE entry_id=?', (entry_id,))
    db.close()


def delete_photos_by_filenames(entry_id, filenames):
    """按文件名删除指定图片"""
    if not filenames:
        return
    for fn in filenames:
        path = os.path.join(UPLOAD_DIR, fn)
        if os.path.exists(path):
            os.remove(path)
    db = DB()
    placeholders = ','.join('?' for _ in filenames)
    db.execute(
        f'DELETE FROM photos WHERE entry_id=? AND filename IN ({placeholders})',
        [entry_id] + list(filenames)
    )
    db.close()


def entry_to_dict(row, photos):
    """把数据库行 + 图片列表转成 dict"""
    return {
        'id':         row[0],
        'date':       row[1],
        'location':   row[2],
        'text':       row[3],
        'created_at': str(row[4]) if row[4] else '',
        'updated_at': str(row[5]) if row[5] else '',
        'photos':     [{'id': p[0], 'filename': p[1]} for p in photos],
    }


def get_entry_with_photos(entry_id):
    db = DB()
    entry = db.fetchone('SELECT * FROM entries WHERE id=?', (entry_id,))
    if not entry:
        db.close()
        return None
    photos = db.fetchall(
        'SELECT id, filename FROM photos WHERE entry_id=? ORDER BY id',
        (entry_id,)
    )
    db.close()
    return entry_to_dict(entry, photos)


def get_all_entries_with_photos():
    db = DB()
    entries = db.fetchall('SELECT * FROM entries ORDER BY date DESC, id DESC')
    result = []
    for entry in entries:
        photos = db.fetchall(
            'SELECT id, filename FROM photos WHERE entry_id=? ORDER BY id',
            (entry[0],)
        )
        result.append(entry_to_dict(entry, photos))
    db.close()
    return result


# ==================== 静态文件 ====================
@app.route('/')
def index():
    return send_from_directory(app.static_folder, 'index.html')


@app.route('/uploads/<filename>')
def uploaded_file(filename):
    return send_from_directory(UPLOAD_DIR, filename)


# ==================== 鉴权 API ====================
@app.route('/api/auth/status', methods=['GET'])
def auth_status():
    has_password = bool(get_setting('password', ''))
    if not has_password:
        return jsonify({'status': 'setup', 'message': '需要设置共享密码'})
    if session.get('authenticated'):
        return jsonify({'status': 'ok', 'message': '已登录'})
    return jsonify({'status': 'login', 'message': '请输入共享密码'})


@app.route('/api/auth/setup', methods=['POST'])
def auth_setup():
    if get_setting('password', ''):
        return jsonify({'error': '密码已设置，请直接登录'}), 400
    data = request.get_json(silent=True) or {}
    pwd = data.get('password', '').strip()
    if len(pwd) < 4:
        return jsonify({'error': '密码至少 4 位'}), 400
    set_setting('password', pwd)
    session['authenticated'] = True
    return jsonify({'ok': True, 'message': '密码设置成功'})


@app.route('/api/auth/login', methods=['POST'])
def auth_login():
    data = request.get_json(silent=True) or {}
    pwd = data.get('password', '').strip()
    if check_password(pwd):
        session['authenticated'] = True
        return jsonify({'ok': True, 'message': '登录成功'})
    return jsonify({'error': '密码错误'}), 403


@app.route('/api/auth/logout', methods=['POST'])
def auth_logout():
    session.pop('authenticated', None)
    return jsonify({'ok': True, 'message': '已退出'})


# ==================== 日记 API ====================
@app.route('/api/entries', methods=['GET'])
@require_auth
def list_entries():
    return jsonify({'entries': get_all_entries_with_photos()})


@app.route('/api/entries/<int:entry_id>', methods=['GET'])
@require_auth
def get_entry(entry_id):
    entry = get_entry_with_photos(entry_id)
    if not entry:
        return jsonify({'error': '记录不存在'}), 404
    return jsonify({'entry': entry})


@app.route('/api/entries', methods=['POST'])
@require_auth
def create_entry():
    date     = request.form.get('date', '').strip()
    location = request.form.get('location', '').strip()
    text     = request.form.get('text', '').strip()

    if not date:
        return jsonify({'error': '请填写日期'}), 400
    if not text and not request.files.getlist('photos'):
        return jsonify({'error': '请至少填写文字或上传照片'}), 400

    db = DB()
    entry_id = db.insert(
        'INSERT INTO entries (date, location, text) VALUES (?, ?, ?)',
        (date, location, text)
    )
    db.close()

    save_photos(entry_id, request.files.getlist('photos'))

    return jsonify({'ok': True, 'entry': get_entry_with_photos(entry_id)}), 201


@app.route('/api/entries/<int:entry_id>', methods=['PUT'])
@require_auth
def update_entry(entry_id):
    db = DB()
    existing = db.fetchone('SELECT id FROM entries WHERE id=?', (entry_id,))
    if not existing:
        db.close()
        return jsonify({'error': '记录不存在'}), 404

    date     = request.form.get('date', '').strip()
    location = request.form.get('location', '').strip()
    text     = request.form.get('text', '').strip()

    if not date:
        db.close()
        return jsonify({'error': '请填写日期'}), 400

    if ENGINE == 'postgres':
        db.execute(
            'UPDATE entries SET date=?, location=?, text=?, updated_at=NOW() WHERE id=?',
            (date, location, text, entry_id)
        )
    else:
        db.execute(
            'UPDATE entries SET date=?, location=?, text=?, updated_at=datetime("now","localtime") WHERE id=?',
            (date, location, text, entry_id)
        )

    # 处理图片
    keep_photos_json = request.form.get('keep_photos', '[]')
    try:
        keep_photos = _json.loads(keep_photos_json)
    except Exception:
        keep_photos = []

    existing_photos = db.fetchall(
        'SELECT filename FROM photos WHERE entry_id=?', (entry_id,)
    )
    existing_filenames = {p[0] for p in existing_photos}
    keep_set = set(keep_photos)
    to_delete = existing_filenames - keep_set

    db.close()

    if to_delete:
        delete_photos_by_filenames(entry_id, list(to_delete))

    save_photos(entry_id, request.files.getlist('photos'))

    return jsonify({'ok': True, 'entry': get_entry_with_photos(entry_id)})


@app.route('/api/entries/<int:entry_id>', methods=['DELETE'])
@require_auth
def delete_entry(entry_id):
    db = DB()
    existing = db.fetchone('SELECT id FROM entries WHERE id=?', (entry_id,))
    if not existing:
        db.close()
        return jsonify({'error': '记录不存在'}), 404
    db.close()

    delete_photos_by_entry(entry_id)

    DB().execute('DELETE FROM entries WHERE id=?', (entry_id,)).close()

    return jsonify({'ok': True, 'message': '已删除'})


# ==================== 设置 API ====================
@app.route('/api/settings/anniversary', methods=['GET'])
@require_auth
def get_anniversary():
    return jsonify({'anniversary': get_setting('anniversary', '')})


@app.route('/api/settings/anniversary', methods=['PUT'])
@require_auth
def set_anniversary():
    data = request.get_json(silent=True) or {}
    date = data.get('anniversary', '').strip()
    set_setting('anniversary', date)
    return jsonify({'ok': True, 'anniversary': date})


@app.route('/api/stats', methods=['GET'])
@require_auth
def get_stats():
    db = DB()
    entry_count = db.fetchone('SELECT COUNT(*) FROM entries')[0]
    photo_count = db.fetchone('SELECT COUNT(*) FROM photos')[0]
    db.close()

    anniversary = get_setting('anniversary', '')
    days = 0
    if anniversary:
        days = (datetime.now().date() - datetime.strptime(anniversary, '%Y-%m-%d').date()).days

    return jsonify({
        'entry_count': entry_count,
        'photo_count': photo_count,
        'anniversary': anniversary,
        'days': days,
    })


# ==================== 启动 ====================
if __name__ == '__main__':
    init_db()
    print(f'Love Diary server started (engine: {ENGINE})')
    print('URL: http://127.0.0.1:5000')
    app.run(host='0.0.0.0', port=5000, debug=True)
