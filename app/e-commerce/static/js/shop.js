/* Bandeh shop: browser storage for two things ONLY.
 *
 * 1. Cart draft ("bandeh-cart-draft"): what the visitor tapped
 *    "add to cart" on. A DRAFT, not the cart. The server owns the
 *    real cart (cart topic) and checkout re-checks everything there.
 *    The draft only remembers which items and how many, so the cart
 *    page can pre-fill. It stores NO prices: prices live on the server.
 * 2. Theme choice ("bandeh-theme"): "dark" (default) or "light" (or "warm").
 *    Dark has a warm near-black background; light has a warm off-white background.
 *
 * Nothing else goes in browser storage. Login state and anything the
 * server must trust live on the server. The allowlist below enforces
 * that: safeSet refuses any key not on the list, so even future code
 * cannot stash something else here by accident.
 */
(function () {
  "use strict";

  var ALLOWED_KEYS = ["bandeh-cart-draft", "bandeh-theme"];
  var CART_KEY = "bandeh-cart-draft";
  var THEME_KEY = "bandeh-theme";

  function safeSet(key, value) {
    if (ALLOWED_KEYS.indexOf(key) === -1) {
      throw new Error("refused to store key: " + key);
    }
    window.localStorage.setItem(key, value);
  }

  /* --- CSRF token ---------------------------------------------------- */
  /* The server sets a signed bandeh_csrf cookie; every state-changing
   * request must echo it back. HTMX gets it as a header automatically
   * here; inline fetch() code reads it via window.BandehCsrfToken().
   * Plain forms carry it as a hidden field rendered by the server. */
  function csrfToken() {
    var match = document.cookie.match(/(?:^|;\s*)bandeh_csrf=([^;]*)/);
    return match ? decodeURIComponent(match[1]) : "";
  }
  window.BandehCsrfToken = csrfToken;

  document.body.addEventListener("htmx:configRequest", function (event) {
    var token = csrfToken();
    if (token) {
      event.detail.headers["X-CSRF-Token"] = token;
    }
  });

  /* --- Cart draft ---------------------------------------------------- */

  function getCartDraft() {
    try {
      var raw = window.localStorage.getItem(CART_KEY);
      if (!raw) return [];
      var parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
      return [];
    }
  }

  function saveCartDraft(draft) {
    safeSet(CART_KEY, JSON.stringify(draft));
  }

  function addToCartDraft(item) {
    // item: {id, name, qty?}. Tapping again grows the qty.
    var draft = getCartDraft();
    var found = null;
    for (var i = 0; i < draft.length; i++) {
      if (draft[i].id === item.id) {
        found = draft[i];
        break;
      }
    }
    var addQty = typeof item.qty === "number" && item.qty > 0 ? item.qty : 1;
    if (found) {
      found.qty += addQty;
    } else {
      draft.push({ id: item.id, name: item.name, qty: addQty });
    }
    saveCartDraft(draft);
    updateCartBadge();
    return draft;
  }

  function removeFromCartDraft(id) {
    var draft = getCartDraft().filter(function (line) {
      return line.id !== id;
    });
    saveCartDraft(draft);
    updateCartBadge();
    return draft;
  }

  function clearCartDraft() {
    saveCartDraft([]);
    updateCartBadge();
  }

  function setCartDraftQty(id, qty) {
    var newQty = parseInt(qty, 10);
    if (isNaN(newQty) || newQty <= 0) {
      return removeFromCartDraft(id);
    }
    var draft = getCartDraft();
    for (var i = 0; i < draft.length; i++) {
      if (draft[i].id === id) {
        draft[i].qty = newQty;
        break;
      }
    }
    saveCartDraft(draft);
    updateCartBadge();
    return draft;
  }

  function cartDraftCount() {
    var total = 0;
    getCartDraft().forEach(function (line) {
      total += line.qty || 0;
    });
    return total;
  }

  /* --- Theme ---------------------------------------------------------- */

  function getTheme() {
    try {
      var stored = window.localStorage.getItem(THEME_KEY);
      if (stored === "light") return "light";
      if (stored === "warm") return "warm";
      return "dark";
    } catch (e) {
      return "dark";
    }
  }

  function applyTheme(name) {
    var isLight = name === "light";
    document.documentElement.setAttribute("data-theme", name);
    if (isLight) {
      document.documentElement.classList.remove("dark");
    } else {
      document.documentElement.classList.add("dark");
    }
    /* Browser chrome (address bar) follows the theme too. */
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute("content", isLight ? "#ffffff" : "#121110");
    }
    var button = document.getElementById("theme-toggle");
    if (button) {
      button.textContent = isLight ? "تیره" : "روشن";
      button.setAttribute(
        "aria-label",
        isLight ? "تغییر به حالت تیره" : "تغییر به حالت روشن"
      );
    }
  }

  function setTheme(name) {
    var next = name === "light" ? "light" : "dark";
    safeSet(THEME_KEY, next);
    applyTheme(next);
    return next;
  }

  function toggleTheme() {
    return setTheme(getTheme() === "light" ? "dark" : "light");
  }

  function toPersianDigits(num) {
    var fa = ["۰", "۱", "۲", "۳", "۴", "۵", "۶", "۷", "۸", "۹"];
    return String(num).replace(/[0-9]/g, function (d) {
      return fa[parseInt(d, 10)];
    });
  }

  /* --- Page wiring ----------------------------------------------------- */

  function updateCartBadge() {
    var count = cartDraftCount();
    var text = count > 0 ? toPersianDigits(count) : "";
    var display = count > 0 ? "" : "none";
    var badge = document.getElementById("cart-count");
    if (badge) {
      badge.textContent = text;
      badge.style.display = display;
    }
    var desktopBadge = document.getElementById("desktop-cart-count");
    if (desktopBadge) {
      desktopBadge.textContent = text;
      desktopBadge.style.display = display;
    }
  }

  /* --- Quantity stepper ------------------------------------------- */
  /* On listing pages (landing, search, category) an add-to-cart button
     becomes a small stepper (- qty +) once its product is in the cart
     draft, so the visitor can choose how many and reduce it. At qty 0
     the stepper turns back into the original + button. The product page
     keeps its own stepper input, so its add button is left alone. */

  function getDraftQty(id) {
    var draft = getCartDraft();
    for (var i = 0; i < draft.length; i++) {
      if (draft[i].id === id) return draft[i].qty || 0;
    }
    return 0;
  }

  var stepperOriginals = {};

  function showStepper(button, id, name) {
    var isRound = button.classList.contains("rounded-full");
    var wrap = document.createElement("div");
    wrap.className = isRound
      ? "flex items-center gap-0.5 rounded-full border theme-border theme-bg-card-subtle shrink-0 select-none"
      : "flex items-center gap-0.5 rounded-xl border theme-border theme-bg-card-subtle shrink-0 select-none";
    wrap.setAttribute("data-stepper-for", id);
    var minus = document.createElement("button");
    minus.type = "button";
    minus.className =
      "min-h-[36px] min-w-[36px] flex items-center justify-center rounded-full theme-btn-secondary text-base font-bold";
    minus.textContent = "−";
    minus.setAttribute("aria-label", "کاهش تعداد");
    var label = document.createElement("span");
    label.className = "min-w-[24px] text-center text-sm font-bold";
    label.textContent = toPersianDigits(getDraftQty(id));
    var plus = document.createElement("button");
    plus.type = "button";
    plus.className = minus.className;
    plus.textContent = "+";
    plus.setAttribute("aria-label", "افزایش تعداد");
    minus.addEventListener("click", function () {
      var current = getDraftQty(id);
      if (current <= 1) {
        removeFromCartDraft(id);
        var original = stepperOriginals[id];
        if (original && wrap.parentNode) {
          wrap.parentNode.replaceChild(original, wrap);
        }
      } else {
        setCartDraftQty(id, current - 1);
        label.textContent = toPersianDigits(current - 1);
      }
    });
    plus.addEventListener("click", function () {
      addToCartDraft({ id: id, name: name, qty: 1 });
      label.textContent = toPersianDigits(getDraftQty(id));
    });
    wrap.appendChild(minus);
    wrap.appendChild(label);
    wrap.appendChild(plus);
    stepperOriginals[id] = button;
    if (button.parentNode) {
      button.parentNode.replaceChild(wrap, button);
    }
  }

  function wireSearchPanel() {
    var toggleBtn = document.getElementById("search-toggle-btn");
    var panel = document.getElementById("search-panel");
    var input = document.getElementById("live-search-input");
    if (!toggleBtn || !panel) return;

    toggleBtn.onclick = function (e) {
      e.stopPropagation();
      var isHidden = panel.classList.contains("hidden");
      if (isHidden) {
        panel.classList.remove("hidden");
        if (input) {
          setTimeout(function () {
            input.focus();
          }, 50);
        }
      } else {
        panel.classList.add("hidden");
      }
    };

    /* Pre-search filters. Condition stays single-select: one picked
       chip, its value in the hidden input. Categories are multi-select
       toggles: each chip is on/off on its own, "همه" clears them all,
       and one hidden input per picked category is kept inside
       #pre-search-category-inputs — so the form submit (Enter or the
       button) and the live search both carry repeated `category`
       params to /search. */
    var categoryInputs = document.getElementById("pre-search-category-inputs");
    var conditionInput = document.getElementById("pre-search-condition");
    var selectedCategories = [];
    function refreshCategoryChips() {
      var chips = panel.querySelectorAll(
        '[data-filter-group="category"] .pre-search-chip'
      );
      for (var i = 0; i < chips.length; i++) {
        var value = chips[i].getAttribute("data-filter-category") || "";
        var on =
          value === ""
            ? selectedCategories.length === 0
            : selectedCategories.indexOf(value) !== -1;
        chips[i].classList.toggle("theme-btn-accent", on);
        chips[i].classList.toggle("theme-btn-secondary", !on);
      }
      if (categoryInputs) {
        categoryInputs.innerHTML = "";
        for (var j = 0; j < selectedCategories.length; j++) {
          var hidden = document.createElement("input");
          hidden.type = "hidden";
          hidden.name = "category";
          hidden.value = selectedCategories[j];
          categoryInputs.appendChild(hidden);
        }
      }
    }
    function retriggerLiveSearch() {
      // Re-run the live search with the new filters, if text is typed.
      if (input && typeof htmx !== "undefined" && htmx.trigger) {
        htmx.trigger(input, "input");
      }
    }
    function pickChip(chip, attr, inputEl) {
      var group = chip.closest("[data-filter-group]");
      if (!group) return;
      var chips = group.querySelectorAll(".pre-search-chip");
      for (var i = 0; i < chips.length; i++) {
        chips[i].classList.remove("theme-btn-accent");
        chips[i].classList.add("theme-btn-secondary");
      }
      chip.classList.add("theme-btn-accent");
      chip.classList.remove("theme-btn-secondary");
      if (inputEl) inputEl.value = chip.getAttribute(attr) || "";
      retriggerLiveSearch();
    }
    panel.addEventListener("click", function (e) {
      var chip = e.target.closest(".pre-search-chip");
      if (!chip) return;
      if (chip.hasAttribute("data-filter-category")) {
        var value = chip.getAttribute("data-filter-category") || "";
        if (value === "") {
          selectedCategories = [];
        } else {
          var idx = selectedCategories.indexOf(value);
          if (idx === -1) {
            selectedCategories.push(value);
          } else {
            selectedCategories.splice(idx, 1);
          }
        }
        refreshCategoryChips();
        retriggerLiveSearch();
      } else if (chip.hasAttribute("data-filter-condition")) {
        pickChip(chip, "data-filter-condition", conditionInput);
      }
    });

    /* Advanced search: land on /search carrying whatever the visitor
       already typed or picked (query, picked categories, condition).
       Without JS the link still lands on plain /search. */
    var advancedLink = document.getElementById("advanced-search-link");
    if (advancedLink) {
      advancedLink.addEventListener("click", function (e) {
        e.preventDefault();
        var params = new URLSearchParams();
        if (input && input.value.trim()) {
          params.set("q", input.value.trim());
        }
        for (var i = 0; i < selectedCategories.length; i++) {
          params.append("category", selectedCategories[i]);
        }
        if (conditionInput && conditionInput.value) {
          params.set("condition", conditionInput.value);
        }
        var qs = params.toString();
        window.location.href = "/search" + (qs ? "?" + qs : "");
      });
    }

    panel.onclick = function (e) {
      e.stopPropagation();
      var item = e.target.closest(".search-result-item");
      if (item) {
        panel.classList.add("hidden");
      }
    };

    document.addEventListener("click", function (e) {
      if (!panel.contains(e.target) && e.target !== toggleBtn) {
        panel.classList.add("hidden");
      }
    });

    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape") {
        panel.classList.add("hidden");
      }
    });
  }

  function updateActiveNav() {
    var p = window.location.pathname;
    var hash = window.location.hash;
    var isShop = (p === "/" && (!hash || hash === "#"));
    var isCat = (
      p === "/categories" ||
      p.indexOf("/categories/") === 0 ||
      p.indexOf("/category") === 0 ||
      hash.indexOf("categories") !== -1
    );
    var isCart = (p === "/cart" || p.indexOf("/cart/") === 0);
    var isAccount = (
      p.indexOf("/auth") === 0 ||
      p.indexOf("/account") === 0 ||
      p.indexOf("/orders") === 0 ||
      p.indexOf("/login") === 0
    );

    /* Desktop header nav: links carry nav-link-* classes. */
    var links = document.querySelectorAll("#desktop-nav a");
    links.forEach(function (l) {
      l.classList.remove("theme-accent", "font-bold");
      l.classList.add("theme-text-muted", "hover:theme-text-main");
    });
    var shopL = document.querySelector("#desktop-nav .nav-link-shop");
    var catL = document.querySelector("#desktop-nav .nav-link-categories");
    var cartL = document.querySelector("#desktop-nav .nav-link-cart");
    var accL = document.querySelector("#desktop-nav .nav-link-account");
    var activeDesktop = null;
    if (isShop && shopL) {
      activeDesktop = shopL;
    } else if (isCat && catL) {
      activeDesktop = catL;
    } else if (isCart && cartL) {
      activeDesktop = cartL;
    } else if (isAccount && accL) {
      activeDesktop = accL;
    }
    if (activeDesktop) {
      activeDesktop.classList.add("theme-accent", "font-bold");
      activeDesktop.classList.remove("theme-text-muted", "hover:theme-text-main");
    }

    /* Mobile bottom nav: HTMX swaps only <main>, so this nav never
       re-renders — without this the highlight stays on the old page
       after every tap. Links have no nav-link-* class, so match by
       href. The label is the direct-child span (the cart badge lives
       inside a div, so :scope keeps it out). */
    var bottomLinks = document.querySelectorAll("nav.fixed.bottom-0 a");
    bottomLinks.forEach(function (l) {
      var href = l.getAttribute("href") || "";
      var key = null;
      if (href === "/") {
        key = "shop";
      } else if (href === "/categories") {
        key = "categories";
      } else if (href === "/cart") {
        key = "cart";
      } else if (href === "/auth/account" || href === "/auth/login") {
        key = "account";
      }
      var active =
        (key === "shop" && isShop) ||
        (key === "categories" && isCat) ||
        (key === "cart" && isCart) ||
        (key === "account" && isAccount);
      l.classList.remove("theme-accent", "font-semibold");
      l.classList.add("theme-text-muted", "hover:theme-text-main");
      var label = l.querySelector(":scope > span");
      if (label) {
        label.classList.remove("font-bold");
      }
      if (active) {
        l.classList.add("theme-accent", "font-semibold");
        l.classList.remove("theme-text-muted", "hover:theme-text-main");
        if (label) {
          label.classList.add("font-bold");
        }
      }
    });
  }

  /* Copy buttons (MCP link on the landing boxes and the guide page):
     clipboard API first, a hidden textarea as fallback for older
     browsers; the button briefly says it worked. */
  function wireCopyButtons() {
    document.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-copy-text]");
      if (!btn) return;
      var text = btn.getAttribute("data-copy-text") || "";
      if (!text) return;
      var done = function () {
        var original = btn.textContent;
        btn.textContent = "کپی شد ✓";
        setTimeout(function () {
          btn.textContent = original;
        }, 2000);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () {
          fallbackCopy(text, done);
        });
      } else {
        fallbackCopy(text, done);
      }
    });
    function fallbackCopy(text, done) {
      var area = document.createElement("textarea");
      area.value = text;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      try {
        document.execCommand("copy");
        done();
      } catch (err) {
        /* Copy failed; the user can select the link text by hand. */
      }
      document.body.removeChild(area);
    }
  }

  /* "Show more" toggles (landing categories and header pre-search
     filters). Handled here by delegation so templates need no inline
     onclick handlers and the CSP can forbid inline scripts. */
  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-toggle-more]");
    if (!btn) return;
    var selector = btn.getAttribute("data-toggle-more");
    if (!selector) return;
    var extras = document.querySelectorAll("." + selector);
    if (!extras.length) return;
    var willShow = extras[0].classList.contains("hidden");
    extras.forEach(function (el) {
      el.classList.toggle("hidden", !willShow);
    });
    var label = btn.querySelector("span");
    if (label) {
      var more = btn.getAttribute("data-label-more") || "";
      var less = btn.getAttribute("data-label-less") || "";
      label.textContent = willShow ? less : more;
    }
  });

  function wirePage() {
    applyTheme(getTheme());
    updateCartBadge();
    wireSearchPanel();
    wireCopyButtons();
    updateActiveNav();
    var toggle = document.getElementById("theme-toggle");
    if (toggle) {
      toggle.addEventListener("click", function () {
        toggleTheme();
      });
    }

    // Quantity stepper wiring
    var stepperMinus = document.getElementById("stepper-minus");
    var stepperPlus = document.getElementById("stepper-plus");
    var stepperInput = document.getElementById("product-quantity");
    if (stepperInput && stepperMinus && stepperPlus) {
      var getMax = function () {
        return parseInt(stepperInput.getAttribute("max") || "99", 10);
      };
      stepperMinus.addEventListener("click", function () {
        var current = parseInt(stepperInput.value, 10) || 1;
        if (current > 1) {
          stepperInput.value = String(current - 1);
        }
      });
      stepperPlus.addEventListener("click", function () {
        var current = parseInt(stepperInput.value, 10) || 1;
        if (current < getMax()) {
          stepperInput.value = String(current + 1);
        }
      });
      stepperInput.addEventListener("change", function () {
        var val = parseInt(stepperInput.value, 10) || 1;
        var maxVal = getMax();
        if (val < 1) val = 1;
        if (val > maxVal) val = maxVal;
        stepperInput.value = String(val);
      });
    }

    // Add to cart buttons. On listing pages the button becomes a
    // quantity stepper once the item is in the draft (see showStepper);
    // the product page has its own stepper input, so its button keeps
    // the plain checkmark behaviour.
    var hasPageStepper = !!document.getElementById("product-quantity");
    var addButtons = document.querySelectorAll("[data-add-to-cart]");
    addButtons.forEach(function (button) {
      var productId = button.getAttribute("data-product-id");
      var productName = button.getAttribute("data-product-name");
      button.addEventListener("click", function () {
        var qtyInput = document.getElementById("product-quantity");
        var qty = qtyInput ? parseInt(qtyInput.value, 10) || 1 : 1;
        addToCartDraft({ id: productId, name: productName, qty: qty });
        if (hasPageStepper) {
          if (button.classList.contains("rounded-full")) {
            button.textContent = "✓";
          } else {
            button.textContent = "✓ در سبد";
          }
        } else {
          showStepper(button, productId, productName);
        }
      });
      if (!hasPageStepper && getDraftQty(productId) > 0) {
        showStepper(button, productId, productName);
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wirePage);
  } else {
    wirePage();
  }

  document.body.addEventListener("htmx:afterSwap", function (evt) {
    if (evt.detail.target && evt.detail.target.tagName === "MAIN") {
      window.scrollTo(0, 0);
      wirePage();
    }
  });

  // Horizontal scroll arrows (best sellers): delegated, HTMX-safe.
  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-scroll-left]");
    if (!btn) return;
    var row = document.getElementById(btn.getAttribute("data-scroll-left"));
    if (row) row.scrollBy({ left: -320, behavior: "smooth" });
  });

  window.addEventListener("popstate", function () {
    updateActiveNav();
  });

  // Exposed for the cart page and tests.
  window.BandehStore = {
    getCartDraft: getCartDraft,
    addToCartDraft: addToCartDraft,
    removeFromCartDraft: removeFromCartDraft,
    setCartDraftQty: setCartDraftQty,
    clearCartDraft: clearCartDraft,
    cartDraftCount: cartDraftCount,
    updateCartBadge: updateCartBadge,
    getTheme: getTheme,
    setTheme: setTheme,
    toggleTheme: toggleTheme,
    toPersianDigits: toPersianDigits,
  };
})();
