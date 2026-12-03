"""Correcciones de la administración: editar cortes abiertos, borrar asistencia y avance, y borrados que no rompen la base."""
from datetime import date, timedelta

from .conftest import crear_empresa, login

LUN = date(2026, 3, 2)  # lunes, semana sin festivos
DOM = LUN + timedelta(days=6)


def _base(client, root):
    out = crear_empresa(client, root, plan="completo")
    h = login(client, "admin@acme.com", out["admin"]["password_temporal"], "acme")
    obra = client.post("/obras", json={"nombre": "Torre"}, headers=h).json()
    d = client.put(f"/obras/{obra['id']}/contrato", headers=h, json={
        "fecha_inicio": str(LUN - timedelta(days=30)), "fecha_fin": str(LUN + timedelta(days=90)),
        "actividades": [{"grupo": 1, "nombre": "MAMPOSTERÍA", "um": "M2", "cantidad": 500, "valor_unitario": 45000}]}).json()
    return h, obra, d["actividades"][0]


def _trabajador(client, h, obra, nombre):
    t = client.post("/personal", json={"nombre": nombre, "jornal": 60000, "examen_fecha": "2026-01-01", "examen_vence": "2027-12-31",
                                       "alturas_fecha": "2026-01-01", "alturas_vence": "2027-12-31"}, headers=h).json()
    client.post("/asignaciones", json={"trabajador_id": t["id"], "obra_id": obra["id"],
                                       "fecha_ingreso": str(LUN - timedelta(days=30))}, headers=h)
    return t


def _asistir(client, h, obra, t, dias, asistio=True):
    for i in dias:
        marca = {"trabajador_id": t["id"], "asistio": asistio} | ({} if asistio else {"motivo": "Sin justificar"})
        r = client.put("/asistencia", json={"obra_id": obra["id"], "fecha": str(LUN + timedelta(days=i)), "marcas": [marca]}, headers=h)
        assert r.status_code == 200, r.text


def _corte(client, h, obra, desde=LUN, hasta=DOM):
    r = client.post("/cortes", json={"desde": str(desde), "hasta": str(hasta), "obra_id": obra["id"]}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


# ---------------- Cortes ----------------
def test_el_corte_abierto_se_borra_aunque_tenga_filas(client, root):
    h, obra, _ = _base(client, root)
    _asistir(client, h, obra, _trabajador(client, h, obra, "Ana"), range(6))
    c = _corte(client, h, obra)
    assert len(c["filas"]) == 1
    assert client.delete(f"/cortes/{c['id']}", headers=h).status_code == 204
    assert client.get("/cortes", headers=h).json()["cortes"] == []


def test_el_corte_abierto_cambia_de_periodo_y_de_personas(client, root):
    h, obra, _ = _base(client, root)
    ana, beto = _trabajador(client, h, obra, "Ana"), _trabajador(client, h, obra, "Beto")
    _asistir(client, h, obra, ana, range(6))
    _asistir(client, h, obra, beto, range(3))
    c = _corte(client, h, obra, hasta=LUN + timedelta(days=2))
    assert {f["nombre"]: f["dias_asistidos"] for f in c["filas"]} == {"Ana": 3, "Beto": 3}

    # ampliar el periodo vuelve a liquidar
    r = client.put(f"/cortes/{c['id']}", headers=h, json={"hasta": str(DOM)})
    assert r.status_code == 200, r.text
    assert r.json()["hasta"] == str(DOM) and r.json()["dias"] == 7
    assert {f["nombre"]: f["dias_asistidos"] for f in r.json()["filas"]} == {"Ana": 6, "Beto": 3}

    # sacar a Beto de este corte, y volverlo a incluir
    r = client.put(f"/cortes/{c['id']}", headers=h, json={"excluidos": [beto["id"]]})
    assert [f["nombre"] for f in r.json()["filas"]] == ["Ana"]
    assert r.json()["excluidos"] == [{"trabajador_id": beto["id"], "nombre": "Beto"}]
    assert r.json()["totales"]["personas"] == 1
    r = client.put(f"/cortes/{c['id']}", headers=h, json={"excluidos": []})
    assert sorted(f["nombre"] for f in r.json()["filas"]) == ["Ana", "Beto"]

    # el periodo no puede cruzarse con otro corte ni quedar al revés
    otro = _corte(client, h, obra, desde=DOM + timedelta(days=1), hasta=DOM + timedelta(days=7))
    assert client.put(f"/cortes/{c['id']}", headers=h, json={"hasta": str(DOM + timedelta(days=2))}).status_code == 409
    assert client.put(f"/cortes/{c['id']}", headers=h, json={"desde": str(DOM), "hasta": str(LUN)}).status_code == 422
    assert client.get(f"/cortes/{otro['id']}", headers=h).status_code == 200


# ---------------- Asistencia ----------------
def test_la_administracion_borra_y_corrige_asistencia(client, root):
    h, obra, _ = _base(client, root)
    ana, beto = _trabajador(client, h, obra, "Ana"), _trabajador(client, h, obra, "Beto")
    _asistir(client, h, obra, ana, [0])
    _asistir(client, h, obra, beto, [0])
    params = {"obra_id": obra["id"], "fecha": str(LUN)}

    # borrar la marca de una persona
    r = client.delete("/asistencia", params={**params, "trabajador_id": beto["id"]}, headers=h)
    assert r.status_code == 200 and r.json()["borradas"] == 1
    vista = client.get("/asistencia", params=params, headers=h).json()
    assert vista["puede_corregir"] is True
    assert {p["nombre"]: p["marca"] is not None for p in vista["personal"]} == {"Ana": True, "Beto": False}

    # corregir a alguien que ya no figura asignado ese día (retiro cargado con fecha anterior)
    asig = client.get("/asignaciones", params={"trabajador_id": ana["id"]}, headers=h).json()[0]
    client.patch(f"/asignaciones/{asig['id']}/retiro", json={"fecha_retiro": str(LUN - timedelta(days=1))}, headers=h)
    vista = client.get("/asistencia", params=params, headers=h).json()
    fila = next(p for p in vista["personal"] if p["nombre"] == "Ana")
    assert fila["asignado"] is False and fila["marca"]["asistio"] is True
    r = client.put("/asistencia", headers=h, json={**params, "marcas": [{"trabajador_id": ana["id"], "asistio": False, "motivo": "Sin justificar"}]})
    assert r.status_code == 200, r.text

    # borrar la lista completa del día
    r = client.delete("/asistencia", params=params, headers=h)
    assert r.status_code == 200 and r.json()["borradas"] == 1
    assert client.delete("/asistencia", params=params, headers=h).status_code == 404


def test_el_sst_no_borra_asistencia(client, root):
    h, obra, _ = _base(client, root)
    ana = _trabajador(client, h, obra, "Ana")
    _asistir(client, h, obra, ana, [0])
    u = client.post("/empresa/usuarios", json={"nombre": "Sara SST", "correo": "sst@acme.com", "rol": "sst"}, headers=h).json()
    hs = login(client, "sst@acme.com", u["password_temporal"], "acme")
    r = client.delete("/asistencia", params={"obra_id": obra["id"], "fecha": str(LUN)}, headers=hs)
    assert r.status_code == 403


def test_un_corte_cerrado_protege_la_asistencia_y_el_avance_que_pago(client, root):
    h, obra, act = _base(client, root)
    ana = _trabajador(client, h, obra, "Ana")
    _asistir(client, h, obra, ana, range(6))
    reg = client.put("/bitacora", headers=h, json={"obra_id": obra["id"], "fecha": str(LUN), "actividad_id": act["id"],
                                                   "cantidad": 10, "trabajadores": [ana["id"]]})
    assert reg.status_code == 200, reg.text
    c = _corte(client, h, obra)
    client.post(f"/cortes/{c['id']}/cerrar", headers=h)
    params = {"obra_id": obra["id"], "fecha": str(LUN)}

    assert client.get("/asistencia", params=params, headers=h).json()["corte_cerrado"]["id"] == c["id"]
    assert client.delete("/asistencia", params=params, headers=h).status_code == 409
    cambio = client.put("/asistencia", headers=h, json={**params, "marcas": [{"trabajador_id": ana["id"], "asistio": False, "motivo": "Sin justificar"}]})
    assert cambio.status_code == 409 and "Reábralo" in cambio.json()["detail"]
    assert client.delete(f"/bitacora/{reg.json()['id']}", headers=h).status_code == 409
    assert client.delete(f"/obras/{obra['id']}/actividades/{act['id']}/avance", headers=h).status_code == 409

    # reabierto, ya se puede corregir; fuera del periodo nunca estuvo bloqueado
    client.post(f"/cortes/{c['id']}/reabrir", headers=h)
    assert client.delete("/asistencia", params=params, headers=h).status_code == 200
    _asistir(client, h, obra, ana, [7])


# ---------------- Avance y actividades ----------------
def test_borrar_el_avance_permite_quitar_el_subitem(client, root):
    h, obra, act = _base(client, root)
    ana = _trabajador(client, h, obra, "Ana")
    _asistir(client, h, obra, ana, [0])
    subs = client.put(f"/obras/{obra['id']}/actividades/{act['id']}/subitems", headers=h, json=[
        {"nombre": "101", "um": "UND", "cantidad": 1, "equivale": 1},
        {"nombre": "102", "um": "UND", "cantidad": 1, "equivale": 1}]).json()["subitems"]
    s101, s102 = sorted(subs, key=lambda s: s["nombre"])
    client.post("/tareas/asignar", headers=h, json={"obra_id": obra["id"], "trabajador_ids": [ana["id"]], "actividad_id": s101["id"],
                                                    "desde": str(LUN)})
    reg = client.put("/bitacora", headers=h, json={"obra_id": obra["id"], "fecha": str(LUN), "actividad_id": s101["id"],
                                                   "cantidad": 1, "trabajadores": [ana["id"]]})
    assert reg.status_code == 200, reg.text

    solo_102 = [{"id": s102["id"], "nombre": "102", "um": "UND", "cantidad": 1, "equivale": 1}]
    bloqueado = client.put(f"/obras/{obra['id']}/actividades/{act['id']}/subitems", headers=h, json=solo_102)
    assert bloqueado.status_code == 409 and "administrador" in bloqueado.json()["detail"]

    r = client.delete(f"/obras/{obra['id']}/actividades/{s101['id']}/avance", headers=h)
    assert r.status_code == 200 and r.json() == {"ok": True, "registros": 1, "cantidad": 1}
    r = client.put(f"/obras/{obra['id']}/actividades/{act['id']}/subitems", headers=h, json=solo_102)
    assert r.status_code == 200, r.text
    assert [s["nombre"] for s in r.json()["subitems"]] == ["102"]
    # la tarea que apuntaba al subítem borrado se fue con él
    assert client.get("/tareas", params={"obra_id": obra["id"], "fecha": str(LUN)}, headers=h).json() == {}


def test_borrar_el_avance_de_un_item_incluye_sus_subitems(client, root):
    h, obra, act = _base(client, root)
    ana = _trabajador(client, h, obra, "Ana")
    subs = client.put(f"/obras/{obra['id']}/actividades/{act['id']}/subitems", headers=h, json=[
        {"nombre": "101", "um": "UND", "cantidad": 1, "equivale": 1},
        {"nombre": "102", "um": "UND", "cantidad": 1, "equivale": 1}]).json()["subitems"]
    for i, s in enumerate(subs):
        client.put("/bitacora", headers=h, json={"obra_id": obra["id"], "fecha": str(LUN + timedelta(days=i)), "actividad_id": s["id"],
                                                 "cantidad": 1, "trabajadores": [ana["id"]]})
    r = client.delete(f"/obras/{obra['id']}/actividades/{act['id']}/avance", headers=h)
    assert r.json()["registros"] == 2


def test_borrar_obra_o_trabajador_con_historia_responde_409(client, root):
    h, obra, _ = _base(client, root)
    ana = _trabajador(client, h, obra, "Ana")
    r = client.delete(f"/personal/{ana['id']}", headers=h)
    assert r.status_code == 409 and "Ana" in r.json()["detail"]
    assert client.delete(f"/obras/{obra['id']}", headers=h).status_code == 409
    # sin historia sí se borran
    libre = client.post("/personal", json={"nombre": "Libre", "jornal": 60000}, headers=h).json()
    assert client.delete(f"/personal/{libre['id']}", headers=h).status_code == 204
    vacia = client.post("/obras", json={"nombre": "Vacía"}, headers=h).json()
    assert client.delete(f"/obras/{vacia['id']}", headers=h).status_code == 204
