/* Клиентский код только нового интерфейса (/v2). Общий для обоих интерфейсов
   код (таймеры, счётчик энергии, защита от двойного нажатия, overlay) — в
   web/templates/_scripts.html и подключается раньше этого файла.

   Всё через делегирование на <body>: содержимое #status-bar перерисовывается
   после каждого действия. */
(function () {
    "use strict";

    /* Полоса энергии на главном экране: общий tickEnergy() обновляет только
       число — подтягиваем за ним <progress id="energy-bar">. Слушатели
       зарегистрированы ПОСЛЕ общих, поэтому срабатывают после tickEnergy. */
    function syncEnergyBar() {
        var bar = document.getElementById("energy-bar");
        var el = document.querySelector("#stats [data-energy]");
        if (!el || !bar) return;
        var v = parseInt(el.textContent, 10);
        if (!Number.isNaN(v)) bar.value = v;
    }
    /* «Через сколько энергия станет полной» — подпись справа от полосы.
       Близнец серверной `_v2_energy_eta` (web/main.py): та же арифметика
       (+1 за interval от stamp), минуты округляются вверх. Править оба. */
    function energyEtaText(energy, max, interval, stamp, now) {
        if (energy >= max || !interval || interval <= 0) return "";
        var seconds = (max - energy) * interval - Math.max(0, now - stamp);
        seconds = Math.round(seconds * 1e6) / 1e6;      // как round(seconds, 6) на сервере
        if (seconds <= 0) return "";
        var minutes = Math.ceil(seconds / 60);
        var hours = Math.floor(minutes / 60);
        var mins = minutes % 60;
        return hours ? hours + " ч " + mins + " мин" : mins + " мин";
    }
    function syncEnergyEta() {
        var out = document.getElementById("energy-eta");
        var el = document.querySelector("#stats [data-energy]");
        if (!out || !el) return;
        var energy = parseInt(el.dataset.energy, 10);
        var max = parseInt(el.dataset.energyMax, 10);
        var stamp = parseFloat(el.dataset.energyStamp);
        var interval = parseFloat(el.dataset.energyInterval);
        if ([energy, max, stamp, interval].some(Number.isNaN)) return;
        var text = energyEtaText(energy, max, interval, stamp, Date.now() / 1000);
        out.textContent = text;
        out.hidden = !text;
    }
    function syncEnergy() { syncEnergyBar(); syncEnergyEta(); }
    setInterval(syncEnergy, 60 * 1000);
    document.addEventListener("DOMContentLoaded", syncEnergy);
    document.body.addEventListener("htmx:afterSwap", syncEnergy);

    /* Выбор часов (экран «Работа»): при смене чипа перерисовываем итог —
       время, шаги, энергию, заработок — из data-o-* выбранного варианта.
       Сами цифры посчитал сервер; здесь только подстановка. */
    function renderHoursSum(radio) {
        var form = radio.closest("[data-hours-form]");
        if (!form) return;
        ["time", "steps", "cost", "salary"].forEach(function (key) {
            var out = form.querySelector('[data-sum="' + key + '"]');
            var value = radio.getAttribute("data-o-" + key);
            if (out && value !== null) out.textContent = value;
        });
    }
    document.body.addEventListener("change", function (e) {
        var radio = e.target;
        if (radio && radio.matches && radio.matches('[data-hours-form] input[type="radio"][name="hours"]')) {
            renderHoursSum(radio);
        }
    });

    /* Браузер может восстановить выбранный чип (перезагрузка, «Назад»), не
       сообщив об этом событием change — тогда итог показывал бы серверный
       вариант, а отправился бы восстановленный. Сверяем при загрузке и после
       каждой перерисовки. */
    function syncAllHoursSums() {
        document.querySelectorAll('[data-hours-form] input[type="radio"][name="hours"]:checked')
            .forEach(renderHoursSum);
    }
    document.addEventListener("DOMContentLoaded", syncAllHoursSums);
    window.addEventListener("pageshow", syncAllHoursSums);
    document.body.addEventListener("htmx:afterSwap", syncAllHoursSums);

    /* Дорожка «туда и обратно» (экран «Приключение»): положение человечка и
       подпись фазы по времени прогулки. Близнец серверной `_v2_journey`
       (web/main.py): первые 45% идём туда, 45–55% на месте, дальше обратно.
       Править оба. */
    var JOURNEY_OUT = 0.45, JOURNEY_BACK = 0.55;
    function journeyState(p) {
        if (p >= 1) return { pos: 0, phase: "done" };
        if (p < JOURNEY_OUT) return { pos: p / JOURNEY_OUT, phase: "out" };
        if (p <= JOURNEY_BACK) return { pos: 1, phase: "at" };
        return { pos: (1 - p) / (1 - JOURNEY_BACK), phase: "back" };
    }
    /* Доля текущего отрезка (туда / на месте / обратно) – жёлтая полоса и процент.
       Близнец серверной `_v2_journey_leg`. */
    function journeyLeg(p) {
        if (p >= 1) return 1;
        if (p < JOURNEY_OUT) return p / JOURNEY_OUT;
        if (p <= JOURNEY_BACK) return (p - JOURNEY_OUT) / (JOURNEY_BACK - JOURNEY_OUT);
        return (p - JOURNEY_BACK) / (1 - JOURNEY_BACK);
    }
    /* «1:12:00», с днями – «2д 3:04:05». Близнец серверной `_v2_clock`. */
    function journeyClock(sec) {
        sec = Math.max(0, Math.floor(sec));
        var d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600);
        var m = Math.floor(sec % 3600 / 60), s = sec % 60;
        var core = h + ":" + (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s;
        return d ? d + "д " + core : core;
    }
    /* Маршрут на карте прогулки: делим линию в точке pos (0 – дом, 1 – место).
       Близнец серверной `_v2_route_split`. */
    function routeSplit(pts, pos, back) {
        pos = Math.max(0, Math.min(1, pos));
        var seg = [], total = 0, i;
        for (i = 1; i < pts.length; i++) {
            var l = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
            seg.push(l); total += l;
        }
        var need = total * pos, done = [pts[0]], here = pts[pts.length - 1], rest = [here], dx = 0;
        for (i = 1; i < pts.length; i++) {
            if (need <= seg[i - 1]) {
                var k = seg[i - 1] ? need / seg[i - 1] : 0;
                here = [pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * k, pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * k];
                rest = [here].concat(pts.slice(i));
                dx = pts[i][0] - pts[i - 1][0];
                break;
            }
            need -= seg[i - 1]; done.push(pts[i]); dx = pts[i][0] - pts[i - 1][0];
        }
        done.push(here);
        /* Остаток – от места к герою: точки пунктира привязаны к месту и не «ползут». */
        rest.reverse();
        /* Обратный путь: пройдено – от места до героя, осталось – от дома до героя. */
        if (back) { var swap = done; done = rest; rest = swap; }
        return { done: done, rest: rest, x: here[0], y: here[1], flip: back ? dx > 0 : dx < 0 };
    }
    function routeLine(pts) {
        return pts.map(function (p) { return p[0].toFixed(1) + "," + p[1].toFixed(1); }).join(" ");
    }
    function drawJourneyMap(box, st) {
        var map = box.querySelector("[data-jmap]");
        if (!map) return;
        if (!map._route) {
            map._route = (map.getAttribute("data-jmap-route") || "").split(" ").filter(Boolean).map(function (t) {
                var xy = t.split(","); return [parseFloat(xy[0]), parseFloat(xy[1])];
            });
        }
        if (map._route.length < 2) return;
        var sp = routeSplit(map._route, st.pos, st.phase === "back" || st.phase === "done");
        var done = routeLine(sp.done), rest = routeLine(sp.rest);
        map.querySelectorAll("[data-jmap-done]").forEach(function (el) { el.setAttribute("points", done); });
        map.querySelectorAll("[data-jmap-rest]").forEach(function (el) { el.setAttribute("points", rest); });
        var hero = map.querySelector("[data-jmap-hero]");
        if (hero) {
            hero.style.left = (sp.x / parseFloat(map.dataset.jmapW) * 100).toFixed(3) + "%";
            hero.style.top = (sp.y / parseFloat(map.dataset.jmapH) * 100).toFixed(3) + "%";
            hero.classList.toggle("is-flip", sp.flip);
        }
    }
    function syncJourney() {
        var clientNow = Date.now() / 1000;
        document.querySelectorAll("[data-journey][data-journey-start-ts]").forEach(function (box) {
            /* Считаем по часам сервера: при первом проходе запоминаем, на сколько
               часы телефона расходятся с серверным «сейчас» из разметки. Иначе при
               спешащих часах кнопка итога появится раньше, чем сервер закроет
               прогулку, и нажатие ничего не даст. */
            if (box.dataset.journeyOffset === undefined) {
                var serverNow = parseFloat(box.dataset.journeyNowTs);
                box.dataset.journeyOffset = Number.isNaN(serverNow) ? "0" : String(serverNow - clientNow);
            }
            var now = clientNow + parseFloat(box.dataset.journeyOffset);
            var start = parseFloat(box.dataset.journeyStartTs);
            var end = parseFloat(box.dataset.journeyEndTs);
            if (Number.isNaN(start) || Number.isNaN(end) || end <= start) return;
            var p = Math.max(0, Math.min(1, (now - start) / (end - start)));
            var st = journeyState(p);
            box.style.setProperty("--journey-x", st.pos.toFixed(4));
            box.classList.toggle("is-back", st.phase === "back" || st.phase === "done");
            var label = box.querySelector("[data-journey-phase]");
            var text = box.getAttribute("data-phase-" + st.phase);
            if (label && text && label.textContent !== text) {
                label.textContent = text;
                /* На узком экране новая подпись может занять две строки –
                   высота блока меняется, окно карты подгоняем заново. */
                var jmHead = box.querySelector("[data-jmap]");
                if (jmHead) jmapFit(jmHead);
            }
            var claim = box.querySelector("[data-journey-claim]");
            if (claim && claim.hidden !== (st.phase !== "done")) {
                claim.hidden = st.phase !== "done";
                var jm = box.querySelector("[data-jmap]");
                if (jm) jmapFit(jm);      /* кнопка итога меняет высоту блока */
            }
            /* Полоса текущего отрезка и процент с сотыми. */
            var leg = (journeyLeg(p) * 100).toFixed(2) + "%";
            var pct = box.querySelector("[data-journey-pct]");
            if (pct) pct.textContent = leg;
            var fill = box.querySelector("[data-journey-fill]");
            if (fill) fill.style.width = leg;
            var total = end - start, t = Math.min(Math.max(now, start), end);
            /* Таймер перед процентом: сколько осталось до конца текущего отрезка. */
            var left = box.querySelector("[data-journey-left]");
            if (left) {
                var edge = st.phase === "out" ? start + total * JOURNEY_OUT
                    : st.phase === "at" ? start + total * JOURNEY_BACK
                    : st.phase === "back" ? end : null;
                var clock = edge === null ? "" : journeyClock(Math.ceil(Math.max(0, edge - t)));
                if (left.textContent !== clock) left.textContent = clock;
                var timer = box.querySelector("[data-journey-timer]");
                if (timer && timer.hidden !== (edge === null)) timer.hidden = edge === null;
            }
            drawJourneyMap(box, st);
        });
    }
    setInterval(syncJourney, 1000);
    document.addEventListener("DOMContentLoaded", syncJourney);
    document.body.addEventListener("htmx:afterSwap", syncJourney);

    /* Карта прогулки – окно, которое можно двигать и масштабировать (0.3.0r).
       Двигает карту обычная прокрутка окна (`.jmap-view`, overflow: auto): упёрлась
       в край – дальше листается страница. Масштаб – ширина слоя в процентах окна
       (1 – карта по ширине окна), кнопками и щипком. Высоту окна подбираем так,
       чтобы блок кончался над нижними вкладками (решение владельца). */
    var JMAP_MAX = 3;
    /* Масштаб и место карты переживают подмену экрана (первая сверка страницы,
       «Обновить»): { route, z, fx, fy } – доли слоя в центре окна. */
    var jmapSaved = null;
    function jmapRemember(map) {
        var view = map.querySelector("[data-jmap-view]"), layer = map.querySelector("[data-jmap-layer]");
        if (!view || !layer || !layer.offsetWidth || !layer.offsetHeight) return;
        jmapSaved = { route: map.getAttribute("data-jmap-route"), z: jmapZoom(map),
            fx: (view.scrollLeft + view.clientWidth / 2) / layer.offsetWidth,
            fy: (view.scrollTop + view.clientHeight / 2) / layer.offsetHeight };
    }
    function jmapZoom(map) { return parseFloat(map.dataset.z || "1"); }
    function jmapSetZoom(map, z, ax, ay) {
        var view = map.querySelector("[data-jmap-view]"), layer = map.querySelector("[data-jmap-layer]");
        if (!view || !layer) return;
        z = Math.max(1, Math.min(JMAP_MAX, z));
        if (ax === undefined) { ax = view.clientWidth / 2; ay = view.clientHeight / 2; }
        var fx = (view.scrollLeft + ax) / (layer.offsetWidth || 1);
        var fy = (view.scrollTop + ay) / (layer.offsetHeight || 1);
        map.dataset.z = String(z);
        layer.style.width = (z * 100) + "%";
        view.scrollLeft = fx * layer.offsetWidth - ax;
        view.scrollTop = fy * layer.offsetHeight - ay;
        var zin = map.querySelector('[data-jmap-zoom="in"]'), zout = map.querySelector('[data-jmap-zoom="out"]');
        if (zin) zin.disabled = z >= JMAP_MAX - 0.001;
        if (zout) zout.disabled = z <= 1.001;
        jmapEdges(map);
    }
    function jmapCenterOn(map, el, smooth) {
        var view = map.querySelector("[data-jmap-view]");
        if (!view || !el) return;
        var left = el.offsetLeft - view.clientWidth / 2, top = el.offsetTop - view.clientHeight / 2;
        if (smooth && view.scrollTo) view.scrollTo({ left: left, top: top, behavior: "smooth" });
        else { view.scrollLeft = left; view.scrollTop = top; }
    }
    /* Указатели «Вершина ↑» / «Дом ↓»: видны, когда значок места или дома за кадром. */
    function jmapEdges(map) {
        var view = map.querySelector("[data-jmap-view]");
        if (!view) return;
        var vr = view.getBoundingClientRect();
        ["dest", "home"].forEach(function (key) {
            var mark = map.querySelector('[data-jmap-mark="' + key + '"]');
            var btn = map.querySelector('[data-jmap-edge="' + key + '"]');
            if (!mark || !btn) return;
            var r = mark.getBoundingClientRect();
            var cx = (r.left + r.right) / 2, cy = (r.top + r.bottom) / 2;
            var above = cy < vr.top + 14, below = cy > vr.bottom - 14;
            var out = above || below || cx < vr.left || cx > vr.right;
            btn.hidden = !out;
            if (!out) return;
            btn.classList.toggle("is-bottom", below);
            var arrow = btn.querySelector("[data-jmap-arrow]");
            if (arrow) arrow.textContent = above ? "↑" : below ? "↓" : cx < vr.left ? "←" : "→";
        });
    }
    function jmapFit(map) {
        var view = map.querySelector("[data-jmap-view]"), layer = map.querySelector("[data-jmap-layer]");
        var box = map.closest("[data-journey]"), bar = document.querySelector(".tabbar");
        if (!view || !layer || !box) return;
        var vr = view.getBoundingClientRect(), br = box.getBoundingClientRect();
        var limit = bar ? bar.getBoundingClientRect().top : window.innerHeight;
        /* Место от верха окна карты (при странице, прокрученной в начало) до вкладок
           минус то, что в блоке стоит под картой. */
        var free = limit - (vr.top + window.scrollY) - (br.bottom - vr.bottom) - 10;
        var full = view.clientWidth * parseFloat(map.dataset.jmapH) / parseFloat(map.dataset.jmapW);
        var mid = view.scrollTop + view.clientHeight / 2;
        view.style.height = Math.round(Math.max(200, Math.min(full, free))) + "px";
        view.scrollTop = mid - view.clientHeight / 2;      /* то же место остаётся в центре */
    }
    function setupJourneyMaps() {
        document.querySelectorAll("[data-jmap]").forEach(function (map) {
            jmapFit(map);
            if (map.dataset.jmapReady) { jmapEdges(map); return; }
            map.dataset.jmapReady = "1";
            var view = map.querySelector("[data-jmap-view]");
            /* Короткая прогулка занимает на карте пятачок: сразу приближаем так,
               чтобы маршрут занял около половины окна. */
            var pts = (map.getAttribute("data-jmap-route") || "").split(" ").filter(Boolean).map(function (t) {
                var xy = t.split(","); return [parseFloat(xy[0]), parseFloat(xy[1])];
            });
            var layer = map.querySelector("[data-jmap-layer]");
            if (jmapSaved && jmapSaved.route === map.getAttribute("data-jmap-route")) {
                var keep = jmapSaved;
                jmapSetZoom(map, keep.z);
                view.scrollLeft = keep.fx * layer.offsetWidth - view.clientWidth / 2;
                view.scrollTop = keep.fy * layer.offsetHeight - view.clientHeight / 2;
                pts = [];
            }
            if (pts.length > 1 && view.clientWidth) {
                var xs = pts.map(function (q) { return q[0]; }), ys = pts.map(function (q) { return q[1]; });
                var k = view.clientWidth / parseFloat(map.dataset.jmapW);
                var bw = (Math.max.apply(null, xs) - Math.min.apply(null, xs)) * k || 1;
                var bh = (Math.max.apply(null, ys) - Math.min.apply(null, ys)) * k || 1;
                var z0 = Math.min(view.clientWidth / bw, view.clientHeight / bh) * 0.55;
                if (z0 > 1) jmapSetZoom(map, Math.round(Math.min(JMAP_MAX, z0) * 2) / 2);
            }
            if (pts.length) jmapCenterOn(map, map.querySelector("[data-jmap-hero]"));
            jmapEdges(map);
            jmapRemember(map);
            view.addEventListener("scroll", function () { jmapEdges(map); jmapRemember(map); }, { passive: true });
            /* Щипок двумя пальцами: масштаб вокруг точки между пальцами. */
            var pinch = null;
            function endPinch() { if (pinch) { pinch = null; view.style.overflow = ""; } }
            function spreadOf(t) { return Math.hypot(t[0].clientX - t[1].clientX, t[0].clientY - t[1].clientY); }
            view.addEventListener("touchstart", function (e) {
                if (e.targetTouches.length === 2) {
                    pinch = { d: spreadOf(e.targetTouches), z: jmapZoom(map) };
                    view.style.overflow = "hidden";      /* на время щипка окно само не прокручивается */
                } else endPinch();
            }, { passive: true });
            view.addEventListener("touchmove", function (e) {
                var t = e.targetTouches;
                if (!pinch || t.length !== 2 || !pinch.d || !e.cancelable) return;
                e.preventDefault();
                var r = view.getBoundingClientRect();
                jmapSetZoom(map, pinch.z * spreadOf(t) / pinch.d,
                    (t[0].clientX + t[1].clientX) / 2 - r.left, (t[0].clientY + t[1].clientY) / 2 - r.top);
                jmapRemember(map);
            }, { passive: false });
            view.addEventListener("touchend", function (e) { if (e.targetTouches.length < 2) endPinch(); }, { passive: true });
            view.addEventListener("touchcancel", endPinch, { passive: true });
        });
    }
    document.addEventListener("click", function (e) {
        var btn = e.target.closest && e.target.closest("[data-jmap-zoom], [data-jmap-center], [data-jmap-edge]");
        if (!btn) return;
        var map = btn.closest("[data-jmap]");
        if (!map) return;
        if (btn.hasAttribute("data-jmap-zoom")) {
            jmapSetZoom(map, jmapZoom(map) + (btn.getAttribute("data-jmap-zoom") === "in" ? 0.5 : -0.5));
            jmapRemember(map);
        } else if (btn.hasAttribute("data-jmap-center")) {
            jmapCenterOn(map, map.querySelector("[data-jmap-hero]"), true);
        } else {
            jmapCenterOn(map, map.querySelector('[data-jmap-mark="' + btn.getAttribute("data-jmap-edge") + '"]'), true);
        }
    });
    document.addEventListener("DOMContentLoaded", setupJourneyMaps);
    window.addEventListener("load", setupJourneyMaps);
    /* Высоту пересчитываем только при смене ширины (поворот, окно): в Safari
       сворачивание панели при прокрутке тоже даёт resize – блок бы прыгал. */
    var jmapWidth = window.innerWidth;
    window.addEventListener("resize", function () {
        if (window.innerWidth === jmapWidth) return;
        jmapWidth = window.innerWidth;
        setupJourneyMaps();
    });
    document.body.addEventListener("htmx:afterSwap", setupJourneyMaps);

    /* Кнопка «завершить», когда таймер сессии дошёл до нуля при открытом экране
       (страница сама не обновляется): <button hidden data-claim-end-ts
       data-claim-now-ts>. Считаем по часам сервера, как дорожка. */
    function syncClaims() {
        var clientNow = Date.now() / 1000;
        document.querySelectorAll("[data-claim-end-ts]").forEach(function (btn) {
            var end = parseFloat(btn.dataset.claimEndTs);
            if (Number.isNaN(end)) return;
            if (btn.dataset.claimOffset === undefined) {
                var serverNow = parseFloat(btn.dataset.claimNowTs);
                btn.dataset.claimOffset = Number.isNaN(serverNow) ? "0" : String(serverNow - clientNow);
            }
            btn.hidden = clientNow + parseFloat(btn.dataset.claimOffset) < end;
        });
    }
    setInterval(syncClaims, 1000);
    document.addEventListener("DOMContentLoaded", syncClaims);
    document.body.addEventListener("htmx:afterSwap", syncClaims);

    /* Раскрыт один блок из группы с общим name (вакансии, прогулки, группы и
       навыки Спортзала). Атрибут name у <details> делает это сам в новых
       браузерах (Safari 17.2+); здесь — то же для старых. */
    document.body.addEventListener("toggle", function (e) {
        var opened = e.target;
        if (!opened.matches || !opened.matches("details[name]") || !opened.open) return;
        var name = opened.getAttribute("name");
        document.querySelectorAll("details[name][open]").forEach(function (other) {
            if (other !== opened && other.getAttribute("name") === name) other.open = false;
        });
        /* Только для блока, на который нажали: чужой toggle (восстановление
           запомненного блока) страницу не двигает. */
        if (tapAnchor && opened.contains(tapAnchor.el)) keepTapAnchor();
    }, true);

    /* Нажатый заголовок остаётся на месте (0.2.9h, просьба владельца). Раскрытие
       одного блока сворачивает соседний с тем же name; если тот был выше, всё
       под ним уезжало вверх — нажатый заголовок улетал за экран (на
       «Достижениях» — на сотни точек). Запоминаем, где был заголовок в момент
       нажатия, и после перестройки страницы докручиваем её на разницу. Два
       захода: перед ближайшей отрисовкой (новые браузеры сворачивают соседа
       сразу) и в обработчике toggle выше (старые — через него). */
    var tapAnchor = null;
    function keepTapAnchor() {
        if (!tapAnchor || !tapAnchor.el.isConnected) return;
        var shift = tapAnchor.el.getBoundingClientRect().top - tapAnchor.top;
        if (Math.abs(shift) >= 1) window.scrollBy(0, shift);
    }
    document.body.addEventListener("click", function (e) {
        var summary = e.target.closest ? e.target.closest("details[name] > summary") : null;
        if (!summary) return;
        var anchor = { el: summary, top: summary.getBoundingClientRect().top };
        tapAnchor = anchor;
        requestAnimationFrame(keepTapAnchor);
        /* Дальше позицию не держим: игрок сам прокручивает страницу. */
        setTimeout(function () { if (tapAnchor === anchor) tapAnchor = null; }, 400);
    }, true);

    /* Отчёт «Пока тебя не было»: крестик убирает блок со страницы. */
    document.body.addEventListener("click", function (e) {
        var close = e.target.closest ? e.target.closest("[data-away-close]") : null;
        if (!close) return;
        var block = document.getElementById("away-report");
        if (block) block.remove();
    });

    /* Карта приключений: нажатие на точку открывает окно этой прогулки
       (data-map-pick → data-map-pane) поверх затемнения, под полоской ресурсов,
       и подсвечивает точку. Закрыть — крестик, нажатие на затемнение
       (data-map-close) или Escape. Листание — стрелки (data-map-step) и свайп
       по окну. Окно закрывается и при любом действии (кнопка «Начать»): ответ
       сервера — идущая прогулка или отказ — не должен оказаться под окном. */
    var mapPicked = null;
    function mapNames(panes) {
        return Array.prototype.map.call(panes.querySelectorAll("[data-map-pane]"), function (pane) {
            return pane.getAttribute("data-map-pane");
        });
    }
    /* Окно прогулки стоит под полоской ресурсов: она и шапка остаются яркими над
       затемнением (класс map-open), верх окна — низ полоски + зазор. */
    function placeMapWindow(open) {
        document.body.classList.toggle("map-open", !!open);
        if (!open) return;
        var bar = document.querySelector(".resbar");
        var panes = document.querySelector("[data-map-panes]");
        if (!bar || !panes) return;
        /* Не выше верха экрана: если полоска не прилипла, окно не уедет за край. */
        var top = Math.max(58, Math.round(bar.getBoundingClientRect().bottom + 14));
        panes.style.setProperty("--adv-top", top + "px");
    }
    window.addEventListener("scroll", function () {
        if (document.body.classList.contains("map-open")) placeMapWindow(true);
    }, { passive: true });
    window.addEventListener("resize", function () {
        if (document.body.classList.contains("map-open")) placeMapWindow(true);
    });

    function applyMapPick() {
        var panes = document.querySelector("[data-map-panes]");
        if (!panes) {
            /* Окон на странице нет (прогулка идёт): снимаем всё, что держало
               окно, иначе полоска ресурсов осталась бы поднятой, а окно само
               открылось бы поверх итога прогулки. */
            mapPicked = null;
            placeMapWindow(false);
            return;
        }
        var found = false;
        panes.querySelectorAll("[data-map-pane]").forEach(function (pane) {
            var on = pane.getAttribute("data-map-pane") === mapPicked;
            pane.hidden = !on;
            if (on) found = true;
        });
        panes.hidden = !found;                 // ничего не выбрано – блока нет
        var backdrop = document.querySelector("[data-map-backdrop]");
        if (backdrop) backdrop.hidden = !found; // затемнение – вместе с карточкой
        document.querySelectorAll("[data-map-pick]").forEach(function (node) {
            var on = found && node.getAttribute("data-map-pick") === mapPicked;
            node.classList.toggle("is-picked", on);
            node.setAttribute("aria-pressed", on ? "true" : "false");
        });
        placeMapWindow(found);
        // Счётчик «N из M» и стрелки: на краях стрелка гаснет, по кругу не листаем.
        var names = mapNames(panes);
        var index = names.indexOf(mapPicked);
        var count = panes.querySelector("[data-map-count]");
        if (count) count.textContent = found ? (index + 1) + " из " + names.length : "";
        panes.querySelectorAll("[data-map-step]").forEach(function (btn) {
            var next = index + parseInt(btn.getAttribute("data-map-step"), 10);
            btn.disabled = !found || next < 0 || next >= names.length;
        });
    }
    function stepMapPick(delta) {
        var panes = document.querySelector("[data-map-panes]");
        if (!panes || !mapPicked) return;
        var names = mapNames(panes);
        var next = names.indexOf(mapPicked) + delta;
        if (next < 0 || next >= names.length) return;
        mapPicked = names[next];
        applyMapPick();
    }
    document.body.addEventListener("click", function (e) {
        if (!e.target.closest) return;
        if (e.target.closest("[data-map-close]")) {      // крестик на карточке
            mapPicked = null;
            applyMapPick();
            return;
        }
        var step = e.target.closest("[data-map-step]");
        if (step) {
            stepMapPick(parseInt(step.getAttribute("data-map-step"), 10));
            return;
        }
        var node = e.target.closest("[data-map-pick]");
        if (!node) return;
        var name = node.getAttribute("data-map-pick");
        mapPicked = mapPicked === name ? null : name;    // повторное нажатие закрывает
        applyMapPick();
    });
    document.addEventListener("keydown", function (e) {
        if (e.key === "Escape" && mapPicked) { mapPicked = null; applyMapPick(); }
    });
    /* Действие (не GET) закрывает окно: свежий фрагмент — идущая прогулка или
       плашка с отказом — показывается без окна поверх. */
    document.body.addEventListener("htmx:beforeSwap", function (e) {
        var cfg = e.detail && e.detail.requestConfig;
        if (cfg && String(cfg.verb || "").toLowerCase() !== "get") mapPicked = null;
    });
    /* Свайп по карточке влево / вправо листает прогулки (то же, что стрелки).
       Жест засчитывается, если палец прошёл по горизонтали 40+ px и заметно
       больше, чем по вертикали (чтобы не мешать прокрутке страницы). */
    var mapSwipe = null;
    document.body.addEventListener("touchstart", function (e) {
        var card = e.target.closest ? e.target.closest("[data-map-panes]") : null;
        var t = e.touches && e.touches[0];
        mapSwipe = card && t ? { x: t.clientX, y: t.clientY } : null;
    }, { passive: true });
    document.body.addEventListener("touchend", function (e) {
        if (!mapSwipe) return;
        var t = e.changedTouches && e.changedTouches[0];
        var start = mapSwipe;
        mapSwipe = null;
        if (!t) return;
        var dx = t.clientX - start.x, dy = t.clientY - start.y;
        if (Math.abs(dx) < 40 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
        stepMapPick(dx < 0 ? 1 : -1);          // влево – следующая, вправо – предыдущая
    }, { passive: true });
    document.addEventListener("DOMContentLoaded", applyMapPick);
    document.body.addEventListener("htmx:afterSwap", applyMapPick);

    /* Запоминание раскрытой группы (экран «Спортзал»): <details data-remember="ключ"
       data-remember-id="значение">. После действия экран перерисовывается
       свёрнутым — раскрываем ту же группу снова. Запоминается надолго (и при
       следующем заходе, пока группу не свернули) — так просил владелец. Хранится в браузере; если
       хранилище недоступно (частный режим), просто ничего не запоминаем. */
    function remembered(key) {
        try { return localStorage.getItem("v2:" + key); } catch (err) { return null; }
    }
    function remember(key, value) {
        try {
            if (value === null) localStorage.removeItem("v2:" + key);
            else localStorage.setItem("v2:" + key, value);
        } catch (err) { /* нет хранилища — не запоминаем */ }
    }
    document.body.addEventListener("toggle", function (e) {
        var box = e.target;
        if (!box.matches || !box.matches("details[data-remember]")) return;
        var key = box.dataset.remember, id = box.dataset.rememberId;
        if (box.open) remember(key, id);
        else if (remembered(key) === id) remember(key, null);
    }, true);
    function restoreRemembered() {
        document.querySelectorAll("details[data-remember]").forEach(function (box) {
            if (!box.open && remembered(box.dataset.remember) === box.dataset.rememberId) box.open = true;
        });
    }
    document.addEventListener("DOMContentLoaded", restoreRemembered);
    document.body.addEventListener("htmx:afterSwap", restoreRemembered);

    /* Ссылка, которая заранее выбирает запоминаемый блок на другом экране:
       <a data-remember-set="ключ" data-remember-value="значение"> (из Банка —
       в Спортзал с раскрытой группой «Банк»). */
    document.body.addEventListener("click", function (e) {
        var link = e.target.closest && e.target.closest("[data-remember-set]");
        if (link) remember(link.dataset.rememberSet, link.dataset.rememberValue);
    });

    /* Экран «Банк»: формы операций свёрнуты; кнопка [data-bank-tab] раскрывает
       свою панель [data-bank-pane], повторное нажатие сворачивает. Раскрыта одна
       форма на весь экран. Что раскрыто, помним до ухода со страницы: после
       ответа сервера экран перерисовывается свёрнутым, а второе снятие подряд
       не должно требовать лишнего нажатия. Если операция стала невозможной
       (кнопка серая, панели нет) — остаётся свёрнуто. */
    var bankOpen = null; /* {card: id карточки, op: ключ операции} */
    function renderBankPanes() {
        document.querySelectorAll("[data-bank-ops]").forEach(function (box) {
            var card = box.closest("[id]");
            var cardId = card ? card.id : "";
            box.querySelectorAll("[data-bank-tab]").forEach(function (btn) {
                var op = btn.getAttribute("data-bank-tab");
                var pane = box.querySelector('[data-bank-pane="' + op + '"]');
                var on = !!(bankOpen && bankOpen.card === cardId && bankOpen.op === op && pane && !btn.disabled);
                btn.classList.toggle("is-on", on);
                btn.setAttribute("aria-expanded", on ? "true" : "false");
                if (pane) pane.hidden = !on;
            });
        });
    }
    document.body.addEventListener("click", function (e) {
        var btn = e.target.closest && e.target.closest("[data-bank-tab]");
        if (!btn || btn.disabled) return;
        var card = btn.closest("[id]");
        var next = { card: card ? card.id : "", op: btn.getAttribute("data-bank-tab") };
        bankOpen = (bankOpen && bankOpen.card === next.card && bankOpen.op === next.op) ? null : next;
        renderBankPanes();
    });
    document.addEventListener("DOMContentLoaded", renderBankPanes);
    document.body.addEventListener("htmx:afterSwap", renderBankPanes);

    /* Поле суммы с быстрыми суммами: <form data-amount-form data-amount-verb>,
       <input data-amount-input>, кнопки <button data-amount-chip data-amount>,
       подпись основной кнопки [data-amount-label]. Быстрая сумма только
       подставляет число. Кнопка с data-amount-all («Всё») ещё и включает режим
       .is-all: вместо основной кнопки показывается «… всё · сумма» — она уходит
       на отдельный адрес и забирает копейки. Правка поля руками режим снимает. */
    function groupDigits(n) {
        return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
    }
    function renderAmount(form, chip) {
        var input = form.querySelector("[data-amount-input]");
        var label = form.querySelector("[data-amount-label]");
        var value = input ? parseInt(input.value, 10) : NaN;
        var verb = form.getAttribute("data-amount-verb") || "";
        if (label) label.textContent = value > 0 ? verb + " " + groupDigits(value) + " $" : verb;
        form.classList.toggle("is-all", !!(chip && chip.hasAttribute("data-amount-all")));
        form.querySelectorAll("[data-amount-chip]").forEach(function (other) {
            other.classList.toggle("is-on", other === chip);
        });
    }
    document.body.addEventListener("click", function (e) {
        var chip = e.target.closest && e.target.closest("[data-amount-chip]");
        if (!chip) return;
        var form = chip.closest("[data-amount-form]");
        var input = form && form.querySelector("[data-amount-input]");
        if (!input) return;
        input.value = chip.getAttribute("data-amount");
        renderAmount(form, chip);
    });
    document.body.addEventListener("input", function (e) {
        if (!e.target.matches || !e.target.matches("[data-amount-input]")) return;
        var form = e.target.closest("[data-amount-form]");
        if (form) renderAmount(form, null);
    });
    /* Enter в поле при включённом «всё»: отправляем ту операцию, что написана
       на видимой кнопке, а не обычную с целой суммой (скрытая основная кнопка
       остаётся кнопкой формы по умолчанию). */
    document.addEventListener("submit", function (e) {
        var form = e.target;
        if (!form.matches || !form.matches("[data-amount-form].is-all")) return;
        var all = form.querySelector(".amount-all");
        if (!all) return;
        e.preventDefault();
        e.stopPropagation();
        all.click();
    }, true);
    /* Браузер может вернуть введённую сумму («Назад») — подпись кнопки сверяем. */
    function syncAmounts() {
        document.querySelectorAll("[data-amount-form]").forEach(function (form) {
            if (!form.classList.contains("is-all")) renderAmount(form, null);
        });
    }
    document.addEventListener("DOMContentLoaded", syncAmounts);
    window.addEventListener("pageshow", syncAmounts);

    /* Экран «Инвентарь»: фильтр по типу и сортировка — без запроса к серверу.
       Строки [data-inv-item] несут data-inv-idx (место в инвентаре; больше —
       новее), -type, -type-rank, -grade-rank (0 — S+), -bonus, -quality. Фильтр прячет
       строки, сортировка переставляет их узлы — индексы в формах не меняются. В браузере запоминается только сортировка.
       Сервер отдаёт «новые сверху» — без JS экран показывает то же самое. */
    var INV_SORTS = {
        "new": function (a, b) { return b.idx - a.idx; },
        "grade": function (a, b) { return a.grade - b.grade || a.type - b.type || b.bonus - a.bonus || b.idx - a.idx; },
        "type": function (a, b) { return a.type - b.type || a.grade - b.grade || b.bonus - a.bonus || b.idx - a.idx; },
        /* Хуже сверху: то, что пора чинить или продавать, видно сразу. */
        "quality": function (a, b) { return a.quality - b.quality || a.grade - b.grade || b.idx - a.idx; }
    };
    /* Фильтр типа и «Дубли» — только на время визита: запомненный фильтр скрыл
       бы свежую находку (остался «Кольца», нашли шлем). Сортировка запоминается. */
    var invFilter = "all";
    var invDupsOnly = false;
    /* Сортировка живёт в переменной, а в хранилище только дублируется: если
       браузер хранилище блокирует, чипы всё равно работают (до ухода со страницы). */
    var invSort = remembered("inv-sort") || "new";
    function applyInventory() {
        var list = document.querySelector("[data-inv-list]");
        /* Списка нет (инвентарь пуст или другой экран) — отбор сбрасываем, чтобы
           он не применился молча, когда предметы появятся снова. */
        if (!list) { invFilter = "all"; invDupsOnly = false; return; }
        var filter = invFilter;
        var sort = invSort;
        /* Сравниваем в цикле, а не селектором: ключ типа приходит из данных. */
        var known = false;
        document.querySelectorAll("[data-inv-filter]").forEach(function (btn) {
            if (btn.getAttribute("data-inv-filter") === filter) known = true;
        });
        /* Типа больше нет (продали последний) — забываем его совсем: иначе
           фильтр молча вернулся бы, когда такой предмет появится снова. */
        if (!known) invFilter = filter = "all";
        if (!INV_SORTS[sort]) sort = "new";
        document.querySelectorAll("[data-inv-filter]").forEach(function (btn) {
            var on = btn.getAttribute("data-inv-filter") === filter;
            btn.classList.toggle("is-on", on);
            btn.setAttribute("aria-pressed", on ? "true" : "false");
        });
        document.querySelectorAll("[data-inv-sort]").forEach(function (btn) {
            var on = btn.getAttribute("data-inv-sort") === sort;
            btn.classList.toggle("is-on", on);
            btn.setAttribute("aria-pressed", on ? "true" : "false");
        });
        /* «Дубли» — только на время визита (не запоминается): иначе в следующий
           раз список молча открылся бы неполным. */
        var dupsBtn = document.querySelector("[data-inv-dups]");
        if (!dupsBtn) invDupsOnly = false;
        if (dupsBtn) {
            dupsBtn.classList.toggle("is-on", invDupsOnly);
            dupsBtn.setAttribute("aria-pressed", invDupsOnly ? "true" : "false");
        }
        var rows = [];
        list.querySelectorAll("[data-inv-item]").forEach(function (el) {
            var hide = (filter !== "all" && el.getAttribute("data-inv-type") !== filter)
                || (invDupsOnly && !el.hasAttribute("data-inv-dup"));
            el.hidden = hide;
            if (hide) el.open = false;
            rows.push({
                el: el,
                idx: parseInt(el.getAttribute("data-inv-idx"), 10) || 0,
                type: parseInt(el.getAttribute("data-inv-type-rank"), 10) || 0,
                grade: parseInt(el.getAttribute("data-inv-grade-rank"), 10) || 0,
                bonus: parseInt(el.getAttribute("data-inv-bonus"), 10) || 0,
                quality: parseFloat(el.getAttribute("data-inv-quality")) || 0
            });
        });
        /* Переставляем сами узлы (не CSS order): порядок для клавиатуры и
           VoiceOver совпадает с видимым. Раскрытая строка остаётся раскрытой. */
        rows.sort(INV_SORTS[sort]).forEach(function (row) { list.appendChild(row.el); });
        var none = document.querySelector("[data-inv-none]");
        if (none) none.hidden = rows.some(function (row) { return !row.el.hidden; });
    }
    document.body.addEventListener("click", function (e) {
        var btn = e.target.closest && e.target.closest("[data-inv-filter], [data-inv-sort], [data-inv-dups]");
        if (!btn) return;
        if (btn.hasAttribute("data-inv-dups")) invDupsOnly = !invDupsOnly;
        else if (btn.hasAttribute("data-inv-filter")) invFilter = btn.getAttribute("data-inv-filter");
        else { invSort = btn.getAttribute("data-inv-sort"); remember("inv-sort", invSort); }
        applyInventory();
    });
    document.addEventListener("DOMContentLoaded", applyInventory);
    document.body.addEventListener("htmx:afterSwap", applyInventory);

    /* Вкладки экрана: кнопки [data-<p>-tab] → блоки [data-<p>-pane], контейнер
       кнопок [data-<p>-tabs]. Выбор держим до ухода со страницы — после действия
       экран перерисовывается, и игрок должен остаться на той же вкладке. Сервер
       может назвать вкладку сам ([data-<p>-force]): предпросмотр живёт на своей
       вкладке. Без JS видны все блоки подряд. Префиксы: eq — «Экипировка»,
       fg — «Кузница», tr — «Достижения». */
    function makeTabs(prefix, initial) {
        var current = initial;
        function render() {
            var bar = document.querySelector("[data-" + prefix + "-tabs]");
            if (!bar) return;
            var forced = bar.getAttribute("data-" + prefix + "-force");
            if (forced) { current = forced; bar.removeAttribute("data-" + prefix + "-force"); }
            bar.querySelectorAll("[data-" + prefix + "-tab]").forEach(function (btn) {
                var on = btn.getAttribute("data-" + prefix + "-tab") === current;
                btn.classList.toggle("is-on", on);
                btn.setAttribute("aria-selected", on ? "true" : "false");
            });
            document.querySelectorAll("[data-" + prefix + "-pane]").forEach(function (pane) {
                pane.hidden = pane.getAttribute("data-" + prefix + "-pane") !== current;
            });
        }
        document.body.addEventListener("click", function (e) {
            var btn = e.target.closest && e.target.closest("[data-" + prefix + "-tab]");
            if (!btn) return;
            current = btn.getAttribute("data-" + prefix + "-tab");
            render();
        });
        document.addEventListener("DOMContentLoaded", render);
        document.body.addEventListener("htmx:afterSwap", render);
    }
    makeTabs("eq", "slots");
    /* «Достижения»: Все / Несобранные / Печати. Плашка на главном ведёт сразу
       на «Несобранные» (`/v2/triumphs#unclaimed`). */
    makeTabs("tr", window.location.hash === "#unclaimed" ? "unclaimed" : "all");
    /* Ссылка «В Кузницу» у пары для крафта ведёт сразу на вкладку «Крафт». */
    makeTabs("fg", window.location.hash === "#craft" ? "craft" : "repair");

    /* Экран «Кузница», ремонт. Процент выбирает игрок («−» / «+», быстрые
       значения, поле). Цена для процента — из таблицы сервера
       [data-fg-costs] = [[шаги, деньги, энергия, «время»], …] для 1…100%: формул
       цены здесь нет, только подстановка. Итоговое качество = текущее +
       процент × множитель навыка (не выше 100). Текст подтверждения (hx-confirm)
       обновляется вместе с ценой — htmx читает его в момент отправки. */
    function fgMoney(n) {
        var parts = Number(n).toFixed(2).split(".");
        return groupDigits(parts[0]) + "." + parts[1];
    }
    function renderRepair(form) {
        var list = form.closest("[data-fg-list]");
        var input = form.querySelector("[data-fg-pct]");
        if (!list || !input) return;
        var costs;
        try { costs = JSON.parse(list.getAttribute("data-fg-costs")); } catch (err) { return; }
        var max = parseInt(form.getAttribute("data-fg-max"), 10) || 1;
        var pct = parseInt(input.value, 10);
        if (Number.isNaN(pct)) return;                 /* поле очищают — не мешаем печатать */
        pct = Math.max(1, Math.min(max, pct));
        var cost = costs[pct - 1];
        if (!cost) return;
        var mult = parseFloat(list.getAttribute("data-fg-mult")) || 1;
        var perPct = parseFloat(list.getAttribute("data-fg-steps-per-pct")) || 0;
        var worn = form.hasAttribute("data-fg-worn-item");
        var before = parseFloat(form.getAttribute("data-fg-q"));
        var restored = Math.min(100 - before, pct * mult);   /* выше 100 качество не поднимается */
        var quality = before + restored;
        function out(name, text) {
            var el = form.querySelector('[data-fg-out="' + name + '"]');
            if (el) el.textContent = text;
        }
        out("steps", groupDigits(cost[0]));
        out("money", fgMoney(cost[1]));
        out("energy", String(cost[2]));
        out("time", cost[3]);
        out("quality", quality.toFixed(2));
        out("life", worn && perPct ? " · хватит примерно на " + groupDigits(Math.round(restored * perPct)) + " шагов" : "");
        var submit = form.querySelector("[data-fg-submit]");
        if (submit) submit.textContent = "Починить на " + pct + "%";
        form.setAttribute("hx-confirm",
            "Починить «" + form.getAttribute("data-fg-title") + "» на " + pct + "%? Спишется: 🏃 " +
            groupDigits(cost[0]) + ", 🔋 " + cost[2] + ", 💰 " + fgMoney(cost[1]) + " $. Займёт " + cost[3] + "." +
            (worn ? " На это время предмет будет снят." : ""));
        form.querySelectorAll("[data-fg-set]").forEach(function (chip) {
            chip.classList.toggle("is-on", parseInt(chip.getAttribute("data-fg-set"), 10) === pct);
        });
    }
    function setRepairPct(form, value) {
        var input = form.querySelector("[data-fg-pct]");
        var max = parseInt(form.getAttribute("data-fg-max"), 10) || 1;
        if (!input) return;
        input.value = String(Math.max(1, Math.min(max, value)));
        renderRepair(form);
    }
    document.body.addEventListener("click", function (e) {
        var btn = e.target.closest && e.target.closest("[data-fg-step], [data-fg-set]");
        if (!btn) return;
        var form = btn.closest("[data-fg-form]");
        var input = form && form.querySelector("[data-fg-pct]");
        if (!input) return;
        if (btn.hasAttribute("data-fg-set")) setRepairPct(form, parseInt(btn.getAttribute("data-fg-set"), 10));
        else setRepairPct(form, (parseInt(input.value, 10) || 0) + parseInt(btn.getAttribute("data-fg-step"), 10));
    });
    document.body.addEventListener("input", function (e) {
        if (!e.target.matches || !e.target.matches("[data-fg-pct]")) return;
        var form = e.target.closest("[data-fg-form]");
        if (form) renderRepair(form);
    });
    /* Ушли из поля с числом вне диапазона — приводим к допустимому. */
    document.body.addEventListener("change", function (e) {
        if (!e.target.matches || !e.target.matches("[data-fg-pct]")) return;
        var form = e.target.closest("[data-fg-form]");
        if (form) setRepairPct(form, parseInt(e.target.value, 10) || 1);
    });

    /* При загрузке и после ответа сервера — подсветить быстрое значение,
       совпадающее с предложенным процентом. */
    function syncRepairs() { document.querySelectorAll("[data-fg-form]").forEach(renderRepair); }
    document.addEventListener("DOMContentLoaded", syncRepairs);
    document.body.addEventListener("htmx:afterSwap", syncRepairs);

    /* Ремонт: сортировка («Качество» — изношенные сверху; «Грейд» — S+ сверху,
       внутри грейда изношенные сверху) и отбор «Только надетые». Сортировка
       запоминается в браузере, отбор — до ухода со страницы. */
    var fgSort = remembered("forge-sort") === "grade" ? "grade" : "quality";
    var fgWornOnly = false;
    function applyForge() {
        var list = document.querySelector("[data-fg-list]");
        if (!list) { fgWornOnly = false; return; }
        document.querySelectorAll("[data-fg-sort]").forEach(function (btn) {
            var on = btn.getAttribute("data-fg-sort") === fgSort;
            btn.classList.toggle("is-on", on);
            btn.setAttribute("aria-pressed", on ? "true" : "false");
        });
        var wornBtn = document.querySelector("[data-fg-worn]");
        if (wornBtn) {
            wornBtn.classList.toggle("is-on", fgWornOnly);
            wornBtn.setAttribute("aria-pressed", fgWornOnly ? "true" : "false");
        }
        var rows = [];
        list.querySelectorAll("[data-fg-item]").forEach(function (el, position) {
            var hide = fgWornOnly && !el.hasAttribute("data-fg-is-worn");
            el.hidden = hide;
            if (hide) el.open = false;
            rows.push({
                el: el, position: position,
                quality: parseFloat(el.getAttribute("data-fg-quality")) || 0,
                grade: parseInt(el.getAttribute("data-fg-grade-rank"), 10) || 0
            });
        });
        rows.sort(function (a, b) {
            if (fgSort === "grade") return a.grade - b.grade || a.quality - b.quality || a.position - b.position;
            return a.quality - b.quality || a.grade - b.grade || a.position - b.position;
        }).forEach(function (row) { list.appendChild(row.el); });
        var none = document.querySelector("[data-fg-none]");
        if (none) none.hidden = rows.some(function (row) { return !row.el.hidden; });
    }
    document.body.addEventListener("click", function (e) {
        var btn = e.target.closest && e.target.closest("[data-fg-sort], [data-fg-worn]");
        if (!btn) return;
        if (btn.hasAttribute("data-fg-worn")) fgWornOnly = !fgWornOnly;
        else { fgSort = btn.getAttribute("data-fg-sort"); remember("forge-sort", fgSort); }
        applyForge();
    });
    document.addEventListener("DOMContentLoaded", applyForge);
    document.body.addEventListener("htmx:afterSwap", applyForge);

    /* Кузница, крафт: игрок отмечает ровно два предмета из группы. Выбранные
       ключи кладём в скрытые item_a / item_b; «Показать результат» доступна
       только при двух отметках, остальные галочки на это время недоступны. */
    function renderPick(form) {
        var boxes = Array.prototype.slice.call(form.querySelectorAll("[data-fg-check]"));
        var picked = boxes.filter(function (box) { return box.checked; });
        var full = picked.length >= 2;
        boxes.forEach(function (box) { box.disabled = full && !box.checked; });
        var a = form.querySelector("[data-fg-a]"), b = form.querySelector("[data-fg-b]");
        if (a) a.value = picked[0] ? picked[0].value : "";
        if (b) b.value = picked[1] ? picked[1].value : "";
        var submit = form.querySelector("[data-fg-pick-submit]");
        if (submit) submit.disabled = picked.length !== 2;
    }
    document.body.addEventListener("change", function (e) {
        if (!e.target.matches || !e.target.matches("[data-fg-check]")) return;
        var form = e.target.closest("[data-fg-pick]");
        if (form) renderPick(form);
    });
    function syncPicks() { document.querySelectorAll("[data-fg-pick]").forEach(renderPick); }
    document.addEventListener("DOMContentLoaded", syncPicks);
    window.addEventListener("pageshow", syncPicks);
    document.body.addEventListener("htmx:afterSwap", syncPicks);
})();

/* Кнопка «Поделиться» у ссылки-приглашения (4.53.6): <button data-share-url
   data-share-text>. На телефоне по защищённому адресу открывает системное меню
   отправки. Системное меню и буфер обмена браузер даёт только по HTTPS – по
   обычному адресу (до 4.53.7) их нет, поэтому есть третий способ: выделить
   ссылку на странице и скопировать её старой командой. Что бы ни сработало,
   кнопка на пару секунд пишет, что произошло. */
(function () {
    function label(btn, text) {
        if (!btn.dataset.label) btn.dataset.label = btn.textContent;     // исходная подпись – один раз
        btn.textContent = text;
        clearTimeout(btn._labelTimer);
        btn._labelTimer = setTimeout(function () { btn.textContent = btn.dataset.label; }, 2000);
    }
    function copyOld(btn, url) {
        // Выделяем саму ссылку на странице: даже если команда копирования не
        // сработает, игроку останется нажать «Скопировать» в меню выделения.
        var box = btn.closest(".note");
        var shown = box ? box.querySelector(".ch-address") : null;
        var ok = false;
        try {
            if (shown) {
                var range = document.createRange();
                range.selectNodeContents(shown);
                var sel = window.getSelection();
                sel.removeAllRanges();
                sel.addRange(range);
            }
            ok = document.execCommand("copy");
        } catch (err) { ok = false; }
        label(btn, ok ? "Скопировано" : "Ссылка выделена – скопируй");
    }
    function copy(btn, url) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(url).then(function () { label(btn, "Скопировано"); },
                                                    function () { copyOld(btn, url); });
        } else {
            copyOld(btn, url);
        }
    }
    document.addEventListener("click", function (e) {
        var btn = e.target.closest("[data-share-url]");
        if (!btn) return;
        var url = btn.getAttribute("data-share-url");
        var text = btn.getAttribute("data-share-text") || "";
        if (navigator.share) {
            navigator.share({ title: text, text: text, url: url }).catch(function (err) {
                // Игрок сам закрыл меню – ничего не делаем; меню не открылось – копируем.
                if (!err || err.name !== "AbortError") copy(btn, url);
            });
            return;
        }
        copy(btn, url);
    });
})();

/* Окно подтверждения в стиле игры (0.3.0m) вместо окна браузера.
   htmx перед отправкой шлёт событие htmx:confirm; если у элемента (или его
   предка) есть hx-confirm – отправку придерживаем и открываем <dialog>.
   «Подтвердить» → issueRequest(true): запрос уходит без повторного вопроса.
   Содержимое – из <template data-confirm> внутри элемента с hx-confirm (макрос
   ui.confirm); шаблона нет – текст самого hx-confirm. Окно модальное: пока оно
   открыто, остальная страница не нажимается, поэтому второй запрос той же
   формы уйти не может; защита от двойного нажатия (_scripts.html) работает как
   раньше – она включается, когда запрос ушёл. */
(function () {
    var dlg = document.getElementById("confirm-dialog");
    if (!dlg || !dlg.showModal) {
        /* Старый браузер (iPhone до 15.4) окно игры открыть не может. У htmx-форм
           остаётся окно браузера (hx-confirm), а обычной форме (выход) его нужно
           дать самим – иначе случайное касание выходит без вопроса. */
        document.addEventListener("submit", function (e) {
            var form = e.target;
            if (!form || !form.hasAttribute || !form.hasAttribute("data-confirm-form")) return;
            if (!window.confirm(form.getAttribute("data-confirm-form") || "")) e.preventDefault();
        });
        return;
    }
    var titleEl = dlg.querySelector("[data-confirm-title]");
    var bodyEl = dlg.querySelector("[data-confirm-body]");
    var okBtn = dlg.querySelector("[data-confirm-ok]");

    function liveText(holder, selector) {
        var el = null;
        try { el = holder.querySelector(selector); } catch (err) { el = null; }
        if (!el) return "";
        var raw = "value" in el && el.tagName !== "BUTTON" ? el.value : el.textContent;
        raw = String(raw == null ? "" : raw).trim();
        /* Число из поля ввода – с пробелами между разрядами, как на экранах. */
        return /^\d+$/.test(raw) ? raw.replace(/\B(?=(\d{3})+(?!\d))/g, " ") : raw;
    }

    /* Окно открывается синхронно по нажатию, и второе касание двойного нажатия
       (на iPhone – через 100–300 мс в ту же точку) попало бы уже по
       «Подтвердить» или по затемнению. Первые 400 мс окно нажатий не принимает.
       Фокус ставим на само окно, а не на кнопку: удержанный Enter в поле суммы
       не должен подтвердить кредит. */
    var OPEN_GUARD_MS = 400;
    var openedAt = 0;
    var onConfirm = null;

    function findTemplate(holder) {
        for (var i = 0; i < holder.children.length; i++) {
            var child = holder.children[i];
            if (child.tagName === "TEMPLATE" && child.hasAttribute("data-confirm")) return child;
        }
        return null;
    }

    function openConfirm(holder, question, run) {
        var tpl = findTemplate(holder);
        bodyEl.textContent = "";
        if (tpl) {
            bodyEl.appendChild(tpl.content.cloneNode(true));
            bodyEl.querySelectorAll("[data-confirm-from]").forEach(function (node) {
                node.textContent = liveText(holder, node.getAttribute("data-confirm-from"));
            });
        } else {
            var p = document.createElement("p");
            p.className = "confirm-text";
            p.textContent = question;
            bodyEl.appendChild(p);
        }
        titleEl.textContent = (tpl && tpl.getAttribute("data-title")) || "Подтвердить?";
        var okFrom = tpl && tpl.getAttribute("data-ok-from");
        okBtn.textContent = (okFrom && liveText(holder, okFrom)) || (tpl && tpl.getAttribute("data-ok")) || "Подтвердить";
        okBtn.classList.toggle("btn-danger", !!(tpl && tpl.hasAttribute("data-danger")));
        onConfirm = run;
        holderNow = holder;
        openedAt = Date.now();
        dlg.showModal();
        dlg.focus();
    }

    document.body.addEventListener("htmx:confirm", function (e) {
        var elt = e.detail && e.detail.elt;
        var holder = elt && elt.closest ? elt.closest("[hx-confirm]") : null;
        if (!holder) return;                   /* подтверждения нет – запрос идёт как обычно */
        var question = holder.getAttribute("hx-confirm");
        if (!question) return;
        e.preventDefault();
        var detail = e.detail;
        openConfirm(holder, question, function () {
            if (detail && detail.issueRequest) detail.issueRequest(true);
        });
    });

    /* Обычная форма (не htmx) с data-confirm-form: то же окно, по «Подтвердить»
       форма отправляется как есть (выход на «Настройках» – после него
       открывается страница входа). */
    document.addEventListener("submit", function (e) {
        var form = e.target;
        if (!form || !form.hasAttribute || !form.hasAttribute("data-confirm-form")) return;
        e.preventDefault();
        openConfirm(form, form.getAttribute("data-confirm-form") || "", function () { form.submit(); });
    });

    /* Раньше общего обработчика (_scripts.html закрывает окно по затемнению):
       нажатия в первые мгновения после открытия гасим целиком. */
    dlg.addEventListener("click", function (e) {
        if (Date.now() - openedAt < OPEN_GUARD_MS) {
            e.preventDefault();
            e.stopPropagation();
            return;
        }
        if (e.target.closest("[data-confirm-ok]")) {
            var run = onConfirm;
            onConfirm = null;
            dlg.close();
            if (run) run();
        } else if (e.target.closest("[data-confirm-cancel]")) {
            dlg.close();
        }
        /* Нажатие на затемнение закрывает окно общим обработчиком (_scripts.html). */
    }, true);
    var holderNow = null;
    /* Пока окно открыто, страница могла обновиться (ответ синхронизации заменил
       #status-bar): формы, о которой спрашивали, уже нет, и htmx молча не
       отправил бы запрос. Окно закрываем – на экране свежие данные. */
    document.body.addEventListener("htmx:afterSwap", function () {
        if (dlg.open && holderNow && !document.body.contains(holderNow)) dlg.close();
    });
    dlg.addEventListener("close", function () { onConfirm = null; holderNow = null; bodyEl.textContent = ""; });
})();

/* ---------- Журнал событий (0.3.0o) ----------
   Экран «Журнал»: фильтр и «Показать ещё» – без запросов, по data-атрибутам
   строк. «Новое» – важные события (завершения, находки) позже отметки
   «просмотрено до». Отметка хранится на устройстве (решение владельца), своя у
   каждого игрока; сервер её не знает и присылает только время событий.
   Просмотренным всё становится в момент открытия журнала: подсветка держится,
   пока страница открыта (seenAtOpen), а при следующем заходе её уже нет.
   Вне журнала – только счётчик «N новых» на «Настройках» (точка на
   шестерёнке убрана в 0.3.0q, решение владельца). */
(function () {
    var PAGE = 50;
    var filter = "main";
    var shown = PAGE;
    var seenAtOpen = null;
    var firstVisit = null;

    function storageKey() {
        var player = "";
        try { player = JSON.parse(document.body.getAttribute("hx-headers") || "{}")["X-2Walks-Save"] || ""; } catch (e) { player = ""; }
        return "2walks.journal.seen:" + player;
    }
    function readSeen() {
        try {
            var value = parseFloat(window.localStorage.getItem(storageKey()));
            return isNaN(value) ? null : value;
        } catch (e) { return null; }
    }
    function writeSeen(ts) {
        try { window.localStorage.setItem(storageKey(), String(ts)); } catch (e) { /* без памяти – без отметки */ }
    }
    function num(el, name) {
        var value = parseFloat(el.getAttribute(name));
        return isNaN(value) ? 0 : value;
    }
    function matches(kind) {
        return filter === "all" || (filter === "main" ? kind !== "minor" : kind === filter);
    }

    function applyJournal() {
        var seen = readSeen();
        /* Последнее важное событие: на «Настройках» – из отметок счётчика
           (новые первыми), в журнале – из строк. */
        var counter = document.querySelector("[data-journal-count]");
        var latest = 0;
        if (counter) {
            var head = parseFloat((counter.getAttribute("data-journal-notable") || "").split(",")[0]);
            if (!isNaN(head)) latest = head;
        }
        var root = document.querySelector("[data-journal]");
        var rows = root ? root.querySelectorAll("[data-jr-row]") : [];
        var i;
        for (i = 0; i < rows.length; i++) {
            if (rows[i].hasAttribute("data-jr-notable")) latest = Math.max(latest, num(rows[i], "data-jr-ts"));
        }
        /* Первое знакомство с журналом на этом устройстве: старое новым не
           считаем. Страница сначала рисуется из памяти сервера, а полный список
           приходит следом – поэтому «всё уже видели» действует до ухода со
           страницы, а не только на первый показ. */
        if (firstVisit === null) firstVisit = seen === null;
        /* В самом журнале отметку ставим и при пустом списке (0): иначе у нового
           игрока каждое открытие было бы «первым», и его первые события никогда
           не подсветились бы. Вне журнала ноль не пишем: пустой ответ сервера
           после перезапуска не должен объявить всю историю новой. */
        if (seen === null) { seen = latest; if (latest || root) writeSeen(latest); }

        if (root) {
            if (firstVisit) seenAtOpen = latest;
            else if (seenAtOpen === null) seenAtOpen = seen;
            if (latest > seen) { seen = latest; writeSeen(latest); }
            var visible = 0, total = 0;
            for (i = 0; i < rows.length; i++) {
                var row = rows[i];
                var isNew = row.hasAttribute("data-jr-notable") && num(row, "data-jr-ts") > seenAtOpen;
                row.classList.toggle("jr-new", isNew);
                var mark = row.querySelector("[data-jr-dot]");
                if (mark) mark.hidden = !isNew;
                var ok = matches(row.getAttribute("data-jr-kind"));
                if (ok) total += 1;
                row.hidden = !(ok && total <= shown);
                if (!row.hidden) visible += 1;
            }
            var days = root.querySelectorAll("[data-jr-day]");
            for (i = 0; i < days.length; i++) {
                var dayRows = days[i].querySelectorAll("[data-jr-row]");
                var first = null;
                for (var k = 0; k < dayRows.length; k++) {
                    dayRows[k].classList.remove("jr-first");
                    if (!first && !dayRows[k].hidden) first = dayRows[k];
                }
                if (first) first.classList.add("jr-first");
                days[i].hidden = !first;
            }
            var more = root.querySelector("[data-jr-more]");
            if (more) more.hidden = total <= shown;
            var empty = root.querySelector("[data-jr-empty]");
            if (empty) empty.hidden = visible > 0;
            var chips = document.querySelectorAll("[data-jr-filter]");
            for (i = 0; i < chips.length; i++) {
                var on = chips[i].getAttribute("data-jr-filter") === filter;
                chips[i].classList.toggle("is-on", on);
                chips[i].setAttribute("aria-pressed", on ? "true" : "false");
            }
        }

        if (counter) {
            var marks = (counter.getAttribute("data-journal-notable") || "").split(",");
            var fresh = 0;
            for (i = 0; i < marks.length; i++) {
                var ts = parseFloat(marks[i]);
                if (!isNaN(ts) && ts > seen) fresh += 1;
            }
            counter.hidden = fresh === 0;
            /* Сервер присылает не больше 60 отметок – дальше честнее «60+». */
            var capped = fresh >= marks.length && marks.length >= 60;
            /* «1 новое», «21 новое», но «2 новых», «11 новых», «60+ новых». */
            var one = !capped && fresh % 10 === 1 && fresh % 100 !== 11;
            counter.textContent = fresh ? (capped ? "60+" : fresh) + (one ? " новое" : " новых") : "";
        }
    }

    document.addEventListener("click", function (e) {
        var target = e.target && e.target.closest ? e.target : null;
        if (!target) return;
        var chip = target.closest("[data-jr-filter]");
        if (chip) { filter = chip.getAttribute("data-jr-filter"); shown = PAGE; applyJournal(); return; }
        if (target.closest("[data-jr-more]")) { shown += PAGE; applyJournal(); }
    });
    document.addEventListener("DOMContentLoaded", applyJournal);
    document.body.addEventListener("htmx:afterSwap", applyJournal);
})();
