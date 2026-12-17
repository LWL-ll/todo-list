"use strict";

const calendar = document.querySelector("[data-calendar]");
const dropForm = document.querySelector("[data-calendar-drop]");

if (calendar && dropForm) {
    let source = null;
    let highlighted = null;

    function highlight(cell) {
        if (cell === highlighted) {
            return;
        }
        highlighted?.classList.remove("calendar-drop-target");
        highlighted = cell;
        highlighted?.classList.add("calendar-drop-target");
    }

    function dayCell(event) {
        return event.target instanceof Element
            ? event.target.closest("[data-calendar-date]")
            : null;
    }

    document.addEventListener("dragstart", (event) => {
        if (!(event.target instanceof Element) || !event.dataTransfer) {
            return;
        }
        source = event.target.closest("[data-schedule-url]");
        if (source) {
            event.dataTransfer.setData("text/plain", source.textContent.trim());
            event.dataTransfer.effectAllowed = "move";
        }
    });

    calendar.addEventListener("dragover", (event) => {
        const cell = dayCell(event);
        if (source && cell) {
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            highlight(cell);
        } else {
            highlight(null);
        }
    });

    calendar.addEventListener("dragleave", (event) => {
        if (!(event.relatedTarget instanceof Node) || !calendar.contains(event.relatedTarget)) {
            highlight(null);
        }
    });

    calendar.addEventListener("drop", (event) => {
        const cell = dayCell(event);
        highlight(null);
        if (!source || !cell) {
            return;
        }
        event.preventDefault();
        dropForm.action = source.dataset.scheduleUrl;
        dropForm.elements.namedItem("scheduled_date").value = cell.dataset.calendarDate;
        source = null;
        dropForm.requestSubmit();
    });

    document.addEventListener("dragend", () => {
        source = null;
        highlight(null);
    });
}
