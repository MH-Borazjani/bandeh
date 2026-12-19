/*
 * Copyright (C) 2026 Mohammadhossein Borazjani
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU Affero General Public License for more details.
 *
 * You should have received a copy of the GNU Affero General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */
(function() {
  var SAMPLE_PRICES = {
    "sample-1": 45000000,
    "sample-2": 28500000,
    "sample-3": 9800000,
    "sample-4": 19000000
  };

  var productCache = {};

  function toPersianDigits(num) {
    var fa = ["۰", "۱", "۲", "۳", "۴", "۵", "۶", "۷", "۸", "۹"];
    return String(num).replace(/[0-9]/g, function (d) {
      return fa[parseInt(d, 10)];
    });
  }

  function getProductImage(prodName, imageUrl) {
    if (imageUrl) return imageUrl;
    var lower = (prodName || "").toLowerCase();
    if (lower.indexOf("fridge") !== -1 || lower.indexOf("یخچال") !== -1) {
      return "/static/img/product-fridge.jpg";
    }
    if (lower.indexOf("tv") !== -1 || lower.indexOf("تلویزیون") !== -1) {
      return "/static/img/product-tv.jpg";
    }
    if (lower.indexOf("wash") !== -1 || lower.indexOf("لباسشویی") !== -1) {
      return "/static/img/product-washer.jpg";
    }
    return "/static/img/product-fridge.jpg";
  }

  function formatPrice(num) {
    if (typeof num !== "number" || isNaN(num)) return "۰";
    return num.toLocaleString("fa-IR");
  }

  function getProductPrice(id, fallbackName) {
    if (productCache[id] !== undefined) {
      return Promise.resolve(productCache[id]);
    }
    if (SAMPLE_PRICES[id]) {
      productCache[id] = { price: SAMPLE_PRICES[id], name: fallbackName, image_url: null };
      return Promise.resolve(productCache[id]);
    }
    return fetch("/products/" + id, {
      headers: { "Accept": "application/json" }
    })
    .then(function(res) {
      if (!res.ok) throw new Error("not found");
      return res.json();
    })
    .then(function(data) {
      productCache[id] = {
        price: data.price_toman || 0,
        name: data.name || fallbackName,
        image_url: data.image_url || null,
        stock: data.stock,
        available: Math.max(0, (data.stock || 0) - (data.reserved || 0))
      };
      return productCache[id];
    })
    .catch(function() {
      productCache[id] = { price: 0, name: fallbackName, image_url: null };
      return productCache[id];
    });
  }

  function renderCart() {
    var draft = window.BandehStore ? window.BandehStore.getCartDraft() : [];
    var emptyState = document.getElementById("cart-empty-state");
    var content = document.getElementById("cart-content");
    var itemsContainer = document.getElementById("cart-items");
    var badge = document.getElementById("cart-item-count-badge");

    if (!draft || draft.length === 0) {
      if (emptyState) emptyState.style.display = "";
      if (content) content.style.display = "none";
      if (badge) badge.style.display = "none";
      return;
    }

    if (emptyState) emptyState.style.display = "none";
    if (content) content.style.display = "";
    if (badge) {
      var totalItems = draft.reduce(function(acc, cur) { return acc + (cur.qty || 0); }, 0);
      badge.textContent = toPersianDigits(totalItems) + " کالا";
      badge.style.display = "";
    }

    var promises = draft.map(function(item) {
      return getProductPrice(item.id, item.name);
    });

    Promise.all(promises).then(function(products) {
      itemsContainer.innerHTML = "";
      var grandTotal = 0;

      draft.forEach(function(item, idx) {
        var prod = products[idx] || { price: 0, name: item.name };
        var linePrice = prod.price * item.qty;
        grandTotal += linePrice;

        var card = document.createElement("div");
        card.className = "theme-bg-card theme-border border rounded-2xl p-3.5 sm:p-4 flex gap-3 sm:gap-4 items-center";

        // Thumbnail on the right in RTL (fills whole box, object-cover, no inner padding)
        var thumbDiv = document.createElement("div");
        thumbDiv.className = "w-16 h-16 sm:w-20 sm:h-20 rounded-xl theme-bg-card-subtle theme-border border shrink-0 overflow-hidden";
        var imgEl = document.createElement("img");
        imgEl.className = "w-full h-full object-cover";
        imgEl.src = getProductImage(prod.name || item.name, prod.image_url);
        imgEl.alt = prod.name || item.name;
        thumbDiv.appendChild(imgEl);
        card.appendChild(thumbDiv);

        // Content on the left in RTL
        var contentDiv = document.createElement("div");
        contentDiv.className = "flex-1 min-w-0 flex flex-col justify-between";

        var headerRow = document.createElement("div");
        headerRow.className = "flex items-start justify-between gap-2 mb-2";

        var nameEl = document.createElement("h3");
        nameEl.className = "font-bold theme-text-main text-sm sm:text-base leading-snug truncate";
        nameEl.textContent = prod.name || item.name;
        headerRow.appendChild(nameEl);

        var removeBtn = document.createElement("button");
        removeBtn.type = "button";
        removeBtn.className = "min-h-[36px] min-w-[36px] flex items-center justify-center text-xs theme-text-muted hover:text-red-500 font-medium select-none";
        removeBtn.setAttribute("aria-label", "حذف " + (prod.name || item.name));
        removeBtn.textContent = "حذف";
        removeBtn.addEventListener("click", function() {
          if (window.BandehStore) {
            window.BandehStore.removeFromCartDraft(item.id);
            renderCart();
          }
        });
        headerRow.appendChild(removeBtn);
        contentDiv.appendChild(headerRow);

        var bottomRow = document.createElement("div");
        bottomRow.className = "flex items-center justify-between pt-1";

        // Stepper
        var stepper = document.createElement("div");
        stepper.className = "flex items-center theme-bg-card-subtle theme-border border rounded-xl p-0.5 gap-1";

        var minusBtn = document.createElement("button");
        minusBtn.type = "button";
        minusBtn.className = "min-h-[36px] min-w-[36px] flex items-center justify-center rounded-lg theme-btn-secondary text-base font-bold select-none";
        minusBtn.textContent = "−";
        minusBtn.setAttribute("aria-label", "کاهش تعداد");
        minusBtn.addEventListener("click", function() {
          if (item.qty > 1) {
            window.BandehStore.setCartDraftQty(item.id, item.qty - 1);
          } else {
            window.BandehStore.removeFromCartDraft(item.id);
          }
          renderCart();
        });

        var qtyInput = document.createElement("span");
        qtyInput.className = "w-8 text-center font-bold text-sm theme-text-main select-none";
        qtyInput.textContent = toPersianDigits(item.qty);

        var plusBtn = document.createElement("button");
        plusBtn.type = "button";
        plusBtn.className = "min-h-[36px] min-w-[36px] flex items-center justify-center rounded-lg theme-btn-secondary text-base font-bold select-none";
        plusBtn.textContent = "+";
        plusBtn.setAttribute("aria-label", "افزایش تعداد");
        plusBtn.addEventListener("click", function() {
          window.BandehStore.setCartDraftQty(item.id, item.qty + 1);
          renderCart();
        });

        stepper.appendChild(minusBtn);
        stepper.appendChild(qtyInput);
        stepper.appendChild(plusBtn);
        bottomRow.appendChild(stepper);

        // Line price
        var priceDiv = document.createElement("div");
        priceDiv.className = "flex items-baseline gap-1";
        var priceVal = document.createElement("span");
        priceVal.className = "theme-accent font-extrabold text-sm sm:text-base";
        priceVal.textContent = formatPrice(linePrice);
        var priceUnit = document.createElement("span");
        priceUnit.className = "text-xs theme-text-muted";
        priceUnit.textContent = "تومان";
        priceDiv.appendChild(priceVal);
        priceDiv.appendChild(priceUnit);
        bottomRow.appendChild(priceDiv);

        contentDiv.appendChild(bottomRow);
        card.appendChild(contentDiv);
        itemsContainer.appendChild(card);
      });

      var totalEl = document.getElementById("cart-total-price");
      if (totalEl) {
        totalEl.textContent = formatPrice(grandTotal);
      }
    });
  }

  function initCartPage() {
    renderCart();

    var clearBtn = document.getElementById("btn-clear-cart");
    if (clearBtn) {
      clearBtn.onclick = function() {
        if (window.BandehStore) {
          window.BandehStore.clearCartDraft();
          renderCart();
        }
      };
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initCartPage);
  } else {
    initCartPage();
  }
})();
