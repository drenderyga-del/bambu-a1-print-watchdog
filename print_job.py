"""Запуск печати на A1 по локальной сети (LAN + Developer Mode).

  python3 print_job.py info  <файл_print.3mf>            — столы, время, пластик, состояние принтера
  python3 print_job.py send  <файл_print.3mf> --plate N  — загрузить и показать, что будет запущено (без старта)
  python3 print_job.py send  <файл_print.3mf> --plate N --yes — загрузить и ЗАПУСТИТЬ

3mf должен быть нарезан (bambu_profile.py / Bambu Studio): внутри Metadata/plate_N.gcode.
Имя задачи = <имя 3mf>_<имя стола>, по нему сторож находит превью модели.
"""
import argparse, ftplib, hashlib, json, os, re, socket, ssl, sys, time, zipfile
import xml.etree.ElementTree as ET
import paho.mqtt.client as mqtt

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from monitor import creds, find_ip


def plates(path):
    z = zipfile.ZipFile(path)
    names = set(z.namelist())
    cfg = z.read('Metadata/model_settings.config').decode() if 'Metadata/model_settings.config' in names else ''
    pnames = dict(re.findall(r'plater_id" value="(\d+)"/>\s*<metadata key="plater_name" value="([^"]*)"', cfg))
    info = {}
    if 'Metadata/slice_info.config' in names:
        for p in ET.fromstring(z.read('Metadata/slice_info.config')).iter('plate'):
            md = {m.get('key'): m.get('value') for m in p.findall('metadata')}
            fil = [f.attrib for f in p.findall('filament')]
            info[md.get('index')] = (md, fil)
    out = []
    for n in sorted({int(m.group(1)) for x in names if (m := re.fullmatch(r'Metadata/plate_(\d+)\.gcode', x))}):
        md, fil = info.get(str(n), ({}, []))
        out.append({'plate': n, 'name': pnames.get(str(n), '') or f'plate_{n}',
                    'time_min': round(float(md.get('prediction', 0) or 0) / 60),
                    'weight_g': md.get('weight'),
                    'filament': ', '.join(f"{f.get('type')} {f.get('color')}" for f in fil)})
    return out


def mqtt_client(ip, sn, code, state):
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    c.username_pw_set('bblp', code); c.tls_set(cert_reqs=ssl.CERT_NONE); c.tls_insecure_set(True)
    def oc(cl, u, f, rc, p=None):
        cl.subscribe(f'device/{sn}/report')
        cl.publish(f'device/{sn}/request', json.dumps({'pushing': {'sequence_id': '0', 'command': 'pushall'}}))
    def om(cl, u, m):
        d = json.loads(m.payload).get('print', {})
        if d.get('command') == 'project_file': state['reply'] = d
        state.update({k: v for k, v in d.items() if k != 'command'})
    c.on_connect = oc; c.on_message = om
    c.connect(ip, 8883, 30); c.loop_start()
    for _ in range(50):
        if 'gcode_state' in state: break
        time.sleep(0.2)
    return c


class FTPS(ftplib.FTP_TLS):  # у Bambu неявный TLS на 990
    def connect(self, host, port, timeout=30):
        self.host, self.port = host, port
        s = socket.create_connection((host, port), timeout)
        self.af = s.family; self.sock = self.context.wrap_socket(s, server_hostname=host)
        self.file = self.sock.makefile('r', encoding='latin-1'); self.welcome = self.getresp(); return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session), size

    def storbinary(self, cmd, fp, blocksize=65536, callback=None, rest=None):
        # как в ftplib, но без conn.unwrap(): сервер Bambu не отвечает на TLS close_notify и всё виснет
        self.voidcmd('TYPE I')
        conn = self.transfercmd(cmd, rest)
        try:
            while buf := fp.read(blocksize):
                conn.sendall(buf)
        finally:
            conn.close()
        return self.voidresp()

    def retr_noclose(self, cmd, callback, blocksize=65536):
        # то же для скачивания: без conn.unwrap()
        self.voidcmd('TYPE I')
        conn = self.transfercmd(cmd)
        try:
            while data := conn.recv(blocksize):
                callback(data)
        finally:
            conn.close()
        return self.voidresp()


def one_plate(path, n):
    import tempfile
    keep = f'Metadata/plate_{n}.gcode'
    out = os.path.join(tempfile.mkdtemp(), os.path.basename(path))
    zin = zipfile.ZipFile(path)
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zout:
        for i in zin.infolist():
            m = re.fullmatch(r'Metadata/plate_(\d+)\.gcode(\.md5)?', i.filename)
            if m and int(m.group(1)) != n: continue
            zout.writestr(i, zin.read(i.filename))
    assert keep in zipfile.ZipFile(out).namelist()
    return out


def upload(ip, code, path, remote):
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    f = FTPS(context=ctx); f.connect(ip, 990); f.login('bblp', code); f.prot_p()
    with open(path, 'rb') as fh:
        f.storbinary(f'STOR {remote}', fh, blocksize=65536)
    size = f.size(remote); f.quit(); return size


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['info', 'send', 'status', 'pause', 'resume', 'stop']); ap.add_argument('file', nargs='?')
    ap.add_argument('--plate', type=int); ap.add_argument('--yes', action='store_true')
    ap.add_argument('--no-level', action='store_true', help='без автокалибровки стола')
    a = ap.parse_args()
    if a.cmd == 'status':  # статус + свежий кадр стола
        from monitor import grab_frame
        sn, code = creds(); ip = find_ip(); st = {}
        c = mqtt_client(ip, sn, code, st); time.sleep(2); c.loop_stop()
        print({k: st.get(k) for k in ('gcode_state', 'subtask_name', 'mc_percent', 'mc_remaining_time',
                                      'layer_num', 'total_layer_num', 'print_error', 'hms')})
        print('катушка:', st.get('vt_tray', {}).get('tray_type'), st.get('vt_tray', {}).get('tray_color'))
        out = os.path.join(HERE, 'frames', 'bed_now.jpg'); open(out, 'wb').write(grab_frame(ip, code))
        print('кадр стола:', out); return
    if a.cmd in ('pause', 'resume', 'stop'):
        sn, code = creds(); ip = find_ip(); st = {}
        c = mqtt_client(ip, sn, code, st)
        c.publish(f'device/{sn}/request', json.dumps({'print': {'sequence_id': '0', 'command': a.cmd, 'param': ''}}))
        want = {'pause': 'PAUSE', 'resume': 'RUNNING', 'stop': ('FAILED', 'IDLE', 'FINISH')}[a.cmd]
        for _ in range(40):
            time.sleep(1)
            if st.get('gcode_state') in (want if isinstance(want, tuple) else (want,)): break
        print('Состояние:', st.get('gcode_state'), '| HMS:', st.get('hms')); c.loop_stop(); return
    if not a.file: sys.exit('укажи файл')
    path = os.path.abspath(a.file); stem = os.path.basename(path)[:-4]
    pl = plates(path)
    sn, code = creds(); ip = find_ip(); st = {}
    c = mqtt_client(ip, sn, code, st)
    spool = st.get('vt_tray', {})
    print(f"Принтер: {st.get('gcode_state')}, катушка: {spool.get('tray_type')} #{(spool.get('tray_color') or '')[:6]}")
    for p in pl:
        print(f"  стол {p['plate']}: «{p['name']}» — {p['time_min']} мин, {p['weight_g']} г, {p['filament']}")
    if a.cmd == 'info' or not pl:
        if not pl: print('В файле нет нарезанных столов (plate_N.gcode).')
        c.loop_stop(); return
    p = next((x for x in pl if x['plate'] == a.plate), None) if a.plate else (pl[0] if len(pl) == 1 else None)
    if not p: sys.exit('Укажи --plate N')
    if st.get('gcode_state') not in ('IDLE', 'FINISH', 'FAILED'):
        sys.exit(f"Принтер занят: {st.get('gcode_state')}")
    if spool.get('tray_type') and spool['tray_type'] not in p['filament']:
        print(f"ВНИМАНИЕ: в файле {p['filament']}, а на катушке {spool['tray_type']}")
    remote = os.path.basename(path).replace(' ', '_')
    if len(pl) > 1:
        # A1 печатает не тот стол из многостольного 3mf (27.11: просили plate_1, напечатал plate_13 —
        # он раньше в zip и начинается так же). Поэтому отправляем копию только с нужным gcode.
        path = one_plate(path, p['plate'])
    size = upload(ip, code, path, remote)
    print(f'Загружено на принтер: {remote} ({size} байт)')
    task = f"{stem}_{p['name']}"
    if not a.yes:
        print(f'Готово к запуску «{task}». Для старта добавь --yes.'); c.loop_stop(); return
    md5 = hashlib.md5(open(path, 'rb').read()).hexdigest().upper()
    cmd = {'print': {'sequence_id': str(int(time.time())), 'command': 'project_file',
                     'param': f"Metadata/plate_{p['plate']}.gcode", 'url': f'file:///sdcard/{remote}',
                     'subtask_name': task, 'md5': md5, 'project_id': '0', 'profile_id': '0', 'task_id': '0',
                     'subtask_id': '0', 'use_ams': False, 'ams_mapping': [], 'timelapse': False,
                     'bed_type': 'auto', 'bed_leveling': not a.no_level, 'flow_cali': False,
                     'vibration_cali': False, 'layer_inspect': False}}
    c.publish(f'device/{sn}/request', json.dumps(cmd))
    for _ in range(60):
        time.sleep(1)
        if st.get('gcode_state') in ('PREPARE', 'RUNNING') or st.get('reply', {}).get('result') == 'failed': break
    print('Ответ принтера:', st.get('reply', {}).get('result'), st.get('reply', {}).get('reason', ''))
    print('Состояние:', st.get('gcode_state'), '| HMS:', st.get('hms'))
    c.loop_stop()


if __name__ == '__main__':
    main()
