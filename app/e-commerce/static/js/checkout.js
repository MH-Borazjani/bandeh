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

  var IRAN_PROVINCES = {};

  function toPersianDigits(num) {
    var fa = ["۰", "۱", "۲", "۳", "۴", "۵", "۶", "۷", "۸", "۹"];
    return String(num).replace(/[0-9]/g, function (d) {
      return fa[parseInt(d, 10)];
    });
  }

  function formatPrice(num) {
    if (typeof num !== "number" || isNaN(num)) return "۰";
    return num.toLocaleString("fa-IR");
  }

  function initSummary() {
    var draft = window.BandehStore ? window.BandehStore.getCartDraft() : [];
    var countEl = document.getElementById("checkout-item-count");
    var totalEl = document.getElementById("checkout-total-price");
    var errorBox = document.getElementById("checkout-error");

    if (!draft || draft.length === 0) {
      if (errorBox) {
        errorBox.textContent = "سبد خرید شما خالی است. لطفاً ابتدا کالایی به سبد اضافه کنید.";
        errorBox.classList.remove("hidden");
      }
      var submitBtn = document.getElementById("btn-submit-order");
      if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.classList.add("opacity-50", "cursor-not-allowed");
      }
      return;
    }

    var totalQty = 0;
    draft.forEach(function(i) { totalQty += (i.qty || 1); });
    if (countEl) countEl.textContent = toPersianDigits(totalQty) + " کالا";

    var promises = draft.map(function(item) {
      if (SAMPLE_PRICES[item.id]) {
        return Promise.resolve(SAMPLE_PRICES[item.id]);
      }
      return fetch("/products/" + item.id, { credentials: "same-origin" })
        .then(function(r) { return r.ok ? r.json() : null; })
        .then(function(p) { return p ? (p.price_toman || 0) : 0; })
        .catch(function() { return 0; });
    });

    Promise.all(promises).then(function(prices) {
      var grandTotal = 0;
      draft.forEach(function(item, idx) {
        grandTotal += (prices[idx] || 0) * (item.qty || 1);
      });
      if (totalEl) totalEl.textContent = formatPrice(grandTotal);
    });
  }

  async function initProvincesAndCities() {
    var provinceSelect = document.getElementById("recipient-province");
    var citySelect = document.getElementById("recipient-city");
    if (!provinceSelect || !citySelect) return;

    try {
      var res = await fetch("/static/data/iran_cities.json");
      if (res.ok) {
        IRAN_PROVINCES = await res.json();
      }
    } catch (e) {
      // Fallback essential provinces if offline
      IRAN_PROVINCES = {
        "تهران": ["تهران", "اسلامشهر", "شهریار", "قدس", "ملارد", "پاکدشت", "ورامین", "ری", "دماوند"],
        "اصفهان": ["اصفهان", "کاشان", "خمینی‌شهر", "نجف‌آباد", "شاهین‌شهر", "شهرضا"],
        "خراسان رضوی": ["مشهد", "نیشابور", "سبزوار", "تربت حیدریه", "کاشمر", "قوچان"],
        "فارس": ["شیراز", "مرودشت", "کازرون", "فسا", "جهرم", "لار"],
        "آذربایجان شرقی": ["تبریز", "مراغه", "مرند", "میانه", "اهر", "بناب"],
        "خوزستان": ["اهواز", "دزفول", "آبادان", "بندر ماهشهر", "خرمشهر", "بهبهان"]
      };
    }

    // Populate province options
    provinceSelect.innerHTML = '<option value="">انتخاب استان...</option>';
    Object.keys(IRAN_PROVINCES).forEach(function(prov) {
      var opt = document.createElement("option");
      opt.value = prov;
      opt.textContent = prov;
      provinceSelect.appendChild(opt);
    });

    provinceSelect.onchange = function() {
      var selected = provinceSelect.value;
      citySelect.innerHTML = "";
      if (!selected || !IRAN_PROVINCES[selected]) {
        citySelect.innerHTML = '<option value="">ابتدا استان را انتخاب کنید</option>';
        return;
      }
      var defaultOpt = document.createElement("option");
      defaultOpt.value = "";
      defaultOpt.textContent = "انتخاب شهر...";
      citySelect.appendChild(defaultOpt);

      IRAN_PROVINCES[selected].forEach(function(city) {
        var opt = document.createElement("option");
        opt.value = city;
        opt.textContent = city;
        citySelect.appendChild(opt);
      });
    };
  }

  function initCheckoutPage() {
    initSummary();
    initProvincesAndCities();

    var form = document.getElementById("checkout-form");
    if (!form) return;

    form.onsubmit = async function(e) {
      e.preventDefault();
      var errorBox = document.getElementById("checkout-error");
      var btn = document.getElementById("btn-submit-order");
      var btnText = document.getElementById("btn-text");

      errorBox.classList.add("hidden");
      errorBox.textContent = "";

      var draft = window.BandehStore ? window.BandehStore.getCartDraft() : [];
      if (!draft || draft.length === 0) {
        errorBox.textContent = "سبد خرید شما خالی است.";
        errorBox.classList.remove("hidden");
        return;
      }

      var name = document.getElementById("recipient-name").value.trim();
      var phone = document.getElementById("recipient-phone").value.trim();
      var province = document.getElementById("recipient-province").value.trim();
      var city = document.getElementById("recipient-city").value.trim();
      var postalCode = document.getElementById("postal-code").value.trim();
      var landlinePhone = document.getElementById("landline-phone") ? document.getElementById("landline-phone").value.trim() : "";
      var plaque = document.getElementById("house-plaque") ? document.getElementById("house-plaque").value.trim() : "";
      var address = document.getElementById("delivery-address").value.trim();

      if (!name || !phone || !province || !city || !postalCode || !plaque || !address) {
        errorBox.textContent = "لطفاً تمامی فیلدهای الزامی ستاره‌دار را تکمیل نمایید.";
        errorBox.classList.remove("hidden");
        return;
      }

      btn.disabled = true;
      btn.classList.add("opacity-75");
      btnText.textContent = "در حال ایجاد سفارش و اتصال به زیبال...";

      var items = draft.map(function(item) {
        return {
          product_id: item.id,
          quantity: item.qty || 1
        };
      });

      try {
        var orderResp = await fetch("/orders", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-CSRF-Token": window.BandehCsrfToken ? window.BandehCsrfToken() : ""
          },
          body: JSON.stringify({
            items: items,
            recipient_name: name,
            recipient_phone: phone,
            province: province,
            city: city,
            postal_code: postalCode,
            landline_phone: landlinePhone,
            plaque: plaque,
            delivery_address: address
          })
        });

        if (orderResp.status === 401 || orderResp.status === 303) {
          window.location.href = "/auth/login";
          return;
        }

        if (!orderResp.ok) {
          var errData = await orderResp.json().catch(function() { return {}; });
          throw new Error(errData.detail || "خطا در ثبت سفارش (کد: " + orderResp.status + ")");
        }

        var order = await orderResp.json();

        var payResp = await fetch("/payments/" + order.id + "/start", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-CSRF-Token": window.BandehCsrfToken ? window.BandehCsrfToken() : ""
          }
        });

        if (!payResp.ok) {
          var payErr = await payResp.json().catch(function() { return {}; });
          throw new Error(payErr.detail || "خطا در اتصال به درگاه پرداخت");
        }

        var payData = await payResp.json();

        if (window.BandehStore && window.BandehStore.clearCartDraft) {
          window.BandehStore.clearCartDraft();
        }

        if (payData.payment_url) {
          window.location.href = payData.payment_url;
        } else {
          throw new Error("آدرس درگاه پرداخت دریافت نشد.");
        }
      } catch (err) {
        btn.disabled = false;
        btn.classList.remove("opacity-75");
        btnText.textContent = "پرداخت و ثبت نهایی سفارش";
        errorBox.textContent = err.message || "خطایی در پردازش رخ داد. لطفاً مجدداً امتحان کنید.";
        errorBox.classList.remove("hidden");
      }
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initCheckoutPage);
  } else {
    initCheckoutPage();
  }
})();
