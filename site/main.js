/* SparkStack landing page behaviour: budget toggle, example tabs, copy buttons.
   No dependencies. The page is fully readable without this file. */
(() => {
  'use strict';

  // Loaded from <head> without defer, so this runs before first paint and
  // styles.css can tell a scripted document (.js) from a plain one.
  document.documentElement.classList.add('js');

  /* 128 GB budget: "ship set" <-> "+ images" (the vision profile). The numbers
     live in the HTML (data-ship / data-all); CSS reacts to data-state on the figure. */
  function initBudget(figure) {
    const buttons = figure.querySelectorAll('.budget__toggle button');
    const swaps = figure.querySelectorAll('.js-swap');
    const show = (state) => {
      figure.dataset.state = state;
      buttons.forEach((button) => {
        button.setAttribute('aria-pressed', String(button.dataset.state === state));
      });
      swaps.forEach((node) => {
        node.textContent = node.dataset[state];
      });
    };
    buttons.forEach((button) => {
      button.addEventListener('click', () => show(button.dataset.state));
    });
  }

  /* Tabs: click, or Left/Right/Home/End on the tab list. */
  function initTabs(box) {
    const tabs = Array.from(box.querySelectorAll('[role="tab"]'));
    const panels = tabs.map((tab) => document.getElementById(tab.getAttribute('aria-controls')));
    const select = (index, focus) => {
      tabs.forEach((tab, i) => {
        const on = i === index;
        tab.setAttribute('aria-selected', String(on));
        tab.tabIndex = on ? 0 : -1;
        panels[i].hidden = !on;
      });
      if (focus) tabs[index].focus();
    };
    tabs.forEach((tab, i) => {
      tab.addEventListener('click', () => select(i, false));
      tab.addEventListener('keydown', (event) => {
        const last = tabs.length - 1;
        const next = {
          ArrowRight: i === last ? 0 : i + 1,
          ArrowLeft: i === 0 ? last : i - 1,
          Home: 0,
          End: last,
        }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        select(next, true);
      });
    });
    select(0, false);
  }

  /* Copy buttons copy the command only, never the sample output. */
  function initCopy(button) {
    if (!navigator.clipboard) {
      button.hidden = true;
      return;
    }
    const label = button.textContent;
    let timer;
    const flash = (text, done) => {
      button.textContent = text;
      button.classList.toggle('is-done', done);
      clearTimeout(timer);
      timer = setTimeout(() => {
        button.textContent = label;
        button.classList.remove('is-done');
      }, 1600);
    };
    button.addEventListener('click', () => {
      const source = document.getElementById(button.dataset.copy);
      navigator.clipboard.writeText(source.textContent.trim()).then(
        () => flash('Copied', true),
        () => flash('Select + copy', false),
      );
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('.budget').forEach(initBudget);
    document.querySelectorAll('[data-tabs]').forEach(initTabs);
    document.querySelectorAll('.copy').forEach(initCopy);
  });
})();
