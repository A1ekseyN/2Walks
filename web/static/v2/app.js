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
            if (label && text && label.textContent !== text) label.textContent = text;
            var claim = box.querySelector("[data-journey-claim]");
            if (claim) claim.hidden = st.phase !== "done";
        });
    }
    setInterval(syncJourney, 1000);
    document.addEventListener("DOMContentLoaded", syncJourney);
    document.body.addEventListener("htmx:afterSwap", syncJourney);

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
    }, true);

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
})();
