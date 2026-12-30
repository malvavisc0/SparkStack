/* SparkStack landing page behaviour:
   hero deck memory highlight, 128 GB budget toggle, example tabs,
   gallery lightbox, copy buttons, mobile nav.
   Zero dependencies; page remains fully readable without this file. */
(() => {
  'use strict';

  // Loaded from <head> without defer so styles.css can distinguish scripted (.js) documents before first paint.
  document.documentElement.classList.add('js');

  /* Hero system deck: hovering or focusing a service highlights its memory slice. */
  function initDeck(deck) {
    const tiles = deck.querySelectorAll('.svc[data-tier]');
    const clear = () => { delete deck.dataset.highlight; };
    tiles.forEach((tile) => {
      const set = () => { deck.dataset.highlight = tile.dataset.tier; };
      tile.addEventListener('mouseenter', set);
      tile.addEventListener('mouseleave', clear);
      tile.addEventListener('focus', set);
      tile.addEventListener('blur', clear);
    });
  }

  /* 128 GB budget: "lean" <-> "ship" <-> "all" (+ images). Numbers live in HTML data attributes. */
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

  /* Gallery lightbox using native <dialog>. */
  function initLightbox(dialog) {
    if (typeof dialog.showModal !== 'function') return;
    const titleEl = document.getElementById('lb-title');
    const metaEl = document.getElementById('lb-meta');
    const imgEl = document.getElementById('lb-img');
    const promptEl = document.getElementById('lb-prompt');
    const closeBtn = dialog.querySelector('.lightbox__close');
    let lastTrigger = null;

    document.querySelectorAll('.out').forEach((fig) => {
      const btn = fig.querySelector('.out__trigger');
      const thumb = fig.querySelector('img');
      if (!btn || !thumb) return;
      btn.addEventListener('click', () => {
        lastTrigger = btn;
        titleEl.textContent = fig.dataset.title || '';
        metaEl.textContent = fig.dataset.meta || '';
        promptEl.textContent = fig.dataset.prompt ? `Prompt: "${fig.dataset.prompt}"` : '';
        imgEl.src = thumb.getAttribute('src');
        imgEl.alt = thumb.alt || '';
        dialog.showModal();
      });
    });

    closeBtn.addEventListener('click', () => dialog.close());
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) dialog.close();
    });
    dialog.addEventListener('close', () => {
      if (lastTrigger) lastTrigger.focus();
    });
  }

  /* Copy buttons copy the command only, never sample output. */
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
      if (!source) return;
      navigator.clipboard.writeText(source.textContent.trim()).then(
        () => flash('Copied', true),
        () => flash('Select + copy', false),
      );
    });
  }

  /* Mobile navigation: disclosure button with outside-click and Escape close. */
  function initNav(button, nav) {
    const setOpen = (open) => {
      button.setAttribute('aria-expanded', String(open));
      nav.classList.toggle('is-open', open);
    };
    const isOpen = () => button.getAttribute('aria-expanded') === 'true';

    button.addEventListener('click', () => setOpen(!isOpen()));
    nav.addEventListener('click', (event) => {
      if (event.target.closest('a')) setOpen(false);
    });
    document.addEventListener('click', (event) => {
      if (!isOpen()) return;
      if (button.contains(event.target) || nav.contains(event.target)) return;
      setOpen(false);
    });
    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape' || !isOpen()) return;
      setOpen(false);
      button.focus();
    });

    const media = window.matchMedia('(max-width: 62rem)');
    media.addEventListener('change', (event) => {
      if (!event.matches) setOpen(false);
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('.deck').forEach(initDeck);
    document.querySelectorAll('.budget').forEach(initBudget);
    document.querySelectorAll('[data-tabs]').forEach(initTabs);
    document.querySelectorAll('.copy').forEach(initCopy);

    const lightbox = document.getElementById('lightbox');
    if (lightbox) initLightbox(lightbox);

    const navToggle = document.querySelector('.nav-toggle');
    const siteNav = document.getElementById('site-nav');
    if (navToggle && siteNav) initNav(navToggle, siteNav);
  });
})();
