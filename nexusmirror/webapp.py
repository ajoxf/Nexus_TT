"""The Mirror's screen, on 127.0.0.1:8030, in the desk's look (section 9).

Read: GET /api/state. Writes, each one switch the trader makes:
    POST /api/mode      {account, mode, typed}   LIVE needs 'LIVE <name>'
    POST /api/follow    {pair, on}
    POST /api/confirm   {con_id} or {spread}     a TT match, once
    POST /api/kill      {} / /api/unkill {}
    POST /api/flatten   {confirm: 'FLATTEN'}     closes every copy in TT
No route opens a trade: copies only ever come from the desk's book.
"""

from flask import Flask, jsonify, render_template, request


def create_app(mirror):
    app = Flask(__name__)

    @app.get('/')
    def index():
        return render_template('index.html')

    @app.get('/api/state')
    def state():
        return jsonify(mirror.public())

    def body():
        return request.get_json(silent=True) or {}

    @app.post('/api/mode')
    def mode():
        b = body()
        return jsonify(mirror.set_mode(b.get('account'), b.get('mode'),
                                       b.get('typed')))

    @app.post('/api/follow')
    def follow():
        b = body()
        return jsonify(mirror.set_follow(b.get('pair'), bool(b.get('on'))))

    @app.post('/api/confirm')
    def confirm():
        b = body()
        if b.get('spread'):
            return jsonify(mirror.mappings.confirm(b['spread'], mirror.clock(),
                                                   section='spreads'))
        return jsonify(mirror.mappings.confirm(b.get('con_id'),
                                               mirror.clock()))

    @app.post('/api/kill')
    def kill():
        return jsonify(mirror.kill('the screen'))

    @app.post('/api/unkill')
    def unkill():
        return jsonify(mirror.unkill())

    @app.post('/api/flatten')
    def flatten():
        if body().get('confirm') != 'FLATTEN':
            return jsonify({'ok': False,
                            'reason': 'type FLATTEN to close every copy'}), 400
        return jsonify(mirror.flatten_all())

    return app
