// 个股与决策页共用。金额以分计，各费项独立取整，每张委托单独计最低佣金。
function tradeFee(amount, sell = false) {
  return amount ? Math.max(500, Math.round(amount / 4000)) + Math.round(amount / 100000)
    + (sell ? Math.round(amount / 2000) : 0) : 0;
}
