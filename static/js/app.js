document.addEventListener("DOMContentLoaded", function () {
  var form = document.getElementById("seat-form");
  if (!form) return;
  var checkboxes = Array.prototype.slice.call(form.querySelectorAll('input[name="seats"]'));
  var count = document.getElementById("seat-count");
  var total = document.getElementById("seat-total");
  var price = Number(total.dataset.price);
  function updateTotal() {
    var selected = checkboxes.filter(function (checkbox) { return checkbox.checked; }).length;
    count.textContent = String(selected);
    total.textContent = "$" + (selected * price).toFixed(2);
  }
  checkboxes.forEach(function (checkbox) { checkbox.addEventListener("change", updateTotal); });
  form.addEventListener("submit", function (event) {
    if (!checkboxes.some(function (checkbox) { return checkbox.checked; })) {
      event.preventDefault();
      window.alert("Please choose at least one seat.");
    }
  });
  updateTotal();
});
