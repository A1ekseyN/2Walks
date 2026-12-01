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

    /* Раскрыта одна вакансия за раз. Атрибут name у <details> делает это сам
       в новых браузерах (Safari 17.2+); здесь — то же для старых. */
    document.body.addEventListener("toggle", function (e) {
        var opened = e.target;
        if (!opened.matches || !opened.matches("details.vacancy") || !opened.open) return;
        document.querySelectorAll("details.vacancy[open]").forEach(function (other) {
            if (other !== opened) other.open = false;
        });
    }, true);
})();
