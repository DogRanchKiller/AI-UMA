// 正式草稿与事后勾选分开读。只有存储失败时才随页内链接携带临时代码。
const pickList = {
  key(day, replay) { return (replay ? 'ashare-review-picks:' : 'ashare-picks:') + day; },
  hash(day, replay, temporary) {
    return `#${day}/${replay?'replay':'picks'}${temporary?'/'+[...temporary].join(','):''}`;
  },
  route() {
    const m = /^#(\d{4}-\d\d-\d\d)\/(picks|replay)(?:\/([a-z0-9,]+))?$/.exec(location.hash);
    return m && {day:m[1], replay:m[2]==='replay', temporary:m[3]?.split(',')};
  },
  read({day,replay,temporary}) {
    let picks = temporary, note = '';
    if (picks) note = '本次使用链接里的临时清单。';
    else try {
      const raw = localStorage.getItem(this.key(day,replay));
      picks = raw===null ? [] : JSON.parse(raw)?.picks;
      if (!Array.isArray(picks)) throw Error();
    } catch { return {codes:[], note:'无法读取本机清单，请回到复盘重新核对。'}; }
    const codes = [...new Set(picks.filter(followCode))];
    if (codes.length!==picks.length) note += '已忽略重复或无效代码。';
    return {codes, note, hash:this.hash(day,replay,temporary && codes)};
  },
  back(day,replay) { return (replay?day+'-事后复盘':'最新')+'.html#lists'; }
};
