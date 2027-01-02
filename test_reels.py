import json, os, tempfile, unittest, unittest.mock
from datetime import datetime, timezone
from pathlib import Path
import reels
from publicar import ErrorSeguro

MANANA = datetime(2026, 12, 28, 12, 41, tzinfo=timezone.utc)  # 9:41 en Chile


class Api:
    uid = '1'
    def __init__(self, media=(), falla=False): self.media, self.falla, self.pasos = list(media), falla, []
    def solicitar(self, m, p, d=None):
        self.pasos.append((m, p))
        if p.endswith('/media') and m == 'GET': return {'data': self.media}
        if p.endswith('/media'): return {'id': 'c1'}
        if p.endswith('media_publish'):
            if self.falla: raise ErrorSeguro('x')
            return {'id': '99'}
        return {'status_code': 'FINISHED'}


def video(i, **k): return {'id': str(i), 'media_type': 'VIDEO', 'media_url': 'u', 'thumbnail_url': 't', 'permalink': 'https://www.instagram.com/reel/x/', 'caption': 'Hola #x\nmás', 'timestamp': 'z', **k}


class Pruebas(unittest.TestCase):
    def setUp(self): self.t = tempfile.TemporaryDirectory(); self.d = Path(self.t.name)
    def tearDown(self): self.t.cleanup()
    def cal(self, ok): return [{'item': 1, 'publish_date': '2026-12-28', 'aprobado': ok, 'caption': 'a', 'portada_ms': 1}]
    @unittest.mock.patch.dict(os.environ, {'PUBLIC_BASE_URL': 'https://ejemplo.cl'})
    def pub(self, api, ok=True, now=MANANA): return reels.publicar(api, self.d, self.cal(ok), now, lambda *a: True, lambda s: None)
    def test_sin_aprobar_no_publica(self):
        a = Api(); self.assertIsNone(self.pub(a, False)); self.assertEqual(a.pasos, [])
    def test_fuera_de_hora(self):
        a = Api(); self.assertIsNone(self.pub(a, True, MANANA.replace(hour=11))); self.assertEqual(a.pasos, [])
    def test_tarde_publica_y_noche_no(self):
        self.assertIsNone(self.pub(Api(), True, MANANA.replace(day=29, hour=1)))  # 22:41 del 28
        self.assertEqual(self.pub(Api(), True, MANANA.replace(hour=23)), '99')  # 20:41
    def test_atrasados(self):
        v = {'published': []}; f = lambda ok, e, n: reels.atrasados(self.cal(ok), e, n)
        self.assertEqual(f(True, v, MANANA), []); self.assertEqual(f(False, v, MANANA.replace(day=30)), [])
        self.assertEqual(f(True, v, MANANA.replace(day=29)), [1]); self.assertEqual(f(True, v, MANANA.replace(day=29, hour=1)), [1])
        self.assertEqual(f(True, {'published': [{'item': 1}]}, MANANA.replace(day=30)), [])
    def test_antes_de_fecha(self): self.assertIsNone(self.pub(Api(), True, MANANA.replace(day=27)))
    def test_publica_una_vez(self):
        self.assertEqual(self.pub(Api()), '99'); a = Api(); self.assertIsNone(self.pub(a)); self.assertIsNone(self.pub(a, True, MANANA.replace(day=29))); self.assertEqual(a.pasos, [])
    def test_envio_incierto_bloquea(self):
        with self.assertRaises(ErrorSeguro): self.pub(Api(falla=True))
        a = Api()
        with self.assertRaises(ErrorSeguro): self.pub(a)
        self.assertEqual(a.pasos, [])
    def test_sincroniza_solo_videos(self):
        n = []; bajar = lambda u, p, t: (n.append(p.name), p.write_bytes(b'x'))
        m = [video(1), video(2, media_type='IMAGE'), video(3, media_url=None), video(4)]
        self.assertEqual([i['id'] for i in reels.sincronizar(Api(m), self.d, bajar)], ['1', '4'])
        self.assertEqual(json.loads((self.d / 'reels.json').read_text())['items'][0]['t'], 'Hola'); n.clear()
        reels.sincronizar(Api([video(4)]), self.d, bajar)
        self.assertEqual(n, []); self.assertFalse((self.d / '1.mp4').exists())
    def test_calendario(self):
        for r in json.loads((reels.ROOT / 'reels_calendario.json').read_text()):
            self.assertTrue(0 < len(r['caption']) <= 2200); self.assertLessEqual(r['caption'].count('#'), 30)
            self.assertTrue((reels.ROOT / 'docs/reels' / f"{r['item']:02d}.mp4").exists())


if __name__ == '__main__': unittest.main()
