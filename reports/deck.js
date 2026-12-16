// Builds reports/mahlas-benchmark.pptx from the benchmark outputs.
// node reports/deck.js <bench dir>   (needs pptxgenjs on NODE_PATH)
const pptxgen = require("pptxgenjs"), fs = require("fs"), path = require("path");
const B = process.argv[2];
const read = f => fs.readFileSync(path.join(B, f), "utf8");
const lines = f => read(f).trim().split("\n").map(JSON.parse);
const first = lines("run1/polyglot.jsonl");
const reps = [1, 2, 3].flatMap(i => lines(`cmp${i}/polyglot.jsonl`)).filter(x => !x.error);
const own = JSON.parse(read("own2/own.json")).filter(r => !r.error);
const X = JSON.parse(read("own2/exposure.json")).files;
const sum = (a, f) => a.reduce((s, x) => s + (f(x) || 0), 0);
const avg = (a, f) => sum(a, f) / a.length;
const pct = (a, b) => (100 * a / b).toFixed(1) + "%";
const ARMS = [["direct", "Düz Claude"], ["passthrough", "Proxy, takma ad yok"], ["mahlas", "mahlas"]];
const COLORS = ["14333B", "9AA9AD", "0F9D8A"];
const of = (a, n) => a.filter(x => x.arm === n);
const solved = a => a.filter(x => x.solved).length;
const xs = Object.values(X), sens = sum(xs, f => f.sensitive), leak = sum(xs, f => f.leaked);
const hid = pct(sum(xs, f => f.hidden_chars), sum(xs, f => f.chars));
const p = new pptxgen(); p.layout = "LAYOUT_WIDE"; p.author = "mahlas"; p.title = "mahlas benchmark";
const slide = t => { const s = p.addSlide(); s.addText(t, { x: .5, y: .3, w: 12.3, h: .9, fontSize: 30, bold: true, color: "14333B", isTextBox: true, margin: 0 }); return s; };
const table = (s, rows, o = {}) => s.addTable(rows.map((r, i) => r.map((c, j) => ({ text: String(c), options: i ? { align: j ? "center" : "left" } : { bold: true, color: "FFFFFF", fill: { color: "14333B" }, align: j ? "center" : "left" } }))), { x: .5, y: 1.45, w: 12.3, fontSize: 15, border: { pt: .5, color: "CCD5D7" }, rowH: .4, ...o });
const note = (s, t, y, h = 1.4) => s.addText(t, { x: .5, y, w: 12.3, h, fontSize: 16, color: "333333", isTextBox: true, valign: "top", margin: 0 });
const stat = (s, i, big, small, color) => { const x = .5 + i * 4.2; s.addShape(p.ShapeType.rect, { x, y: 1.7, w: 3.9, h: 2.6, fill: { color: "F1F5F5" }, line: { color: "F1F5F5" } }); s.addText(big, { x, y: 1.95, w: 3.9, h: 1.2, fontSize: 54, bold: true, color, align: "center", isTextBox: true }); s.addText(small, { x: x + .2, y: 3.15, w: 3.5, h: 1, fontSize: 15, color: "333333", align: "center", isTextBox: true, valign: "top" }); };

let s = slide("mahlas hassas isimleri gizledi ve kodlamayı ek olarak bozmadı");
stat(s, 0, `${sens - leak}/${sens}`, "kendi test projemde hassas geçiş gizlendi", "0F9D8A");
stat(s, 1, `${solved(of(reps, "mahlas"))} / ${solved(of(reps, "passthrough"))}`, "çözülen oturum: mahlas / takma adsız proxy (27 oturumda)", "14333B");
stat(s, 2, `${solved(of(reps, "direct"))}`, "çözülen oturum: düz Claude (27 oturumda). Fark proxy kurulumundan geliyor", "B4532A");
note(s, "Claude Code (sonnet), headless. Zor alt küme: ilk koşuda herhangi bir kolun takıldığı 9 görev, 3'er tekrar. Bu yüzden oranlar genel başarı oranı değildir.", 4.8);

s = slide("Üç kol, aynı görevler");
table(s, [["Kol", "Ne fark ediyor"], ["Düz Claude", "Doğrudan API'ye bağlanır"], ["Proxy, takma ad yok", "Özel base URL ve gereksiz trafik kapalı (mahlas ile aynı istemci ayarı), metin değişmez"], ["mahlas", "Aynı ayar, artı takma ad; sözlüğü mahlas scan ve yerel model (mimo-v2.6:9b) çıkarır"]], { colW: [3.2, 9.1] });
note(s, "Proxy ile mahlas arasındaki fark takma adın etkisidir. Düz Claude ile proxy arasındaki fark istemci kurulumunun etkisidir.", 4.2);

s = slide("Takma adın ölçülebilir bir kodlama maliyeti çıkmadı");
s.addChart(p.ChartType.bar, ARMS.map(([a, n]) => ({ name: n, labels: ["Çözülen oturum (%)", "Geçen test (%)"], values: [100 * solved(of(reps, a)) / of(reps, a).length, 100 * sum(of(reps, a), x => x.passed) / sum(of(reps, a), x => x.total)].map(v => Math.round(v)) })), { x: .5, y: 1.4, w: 8.6, h: 5.2, barDir: "col", chartColors: COLORS, showValue: true, dataLabelFontSize: 13, showLegend: true, legendPos: "b", legendFontSize: 13, catAxisLabelFontSize: 13, valAxisMinVal: 0, valAxisMaxVal: 100, valGridLine: { color: "DDDDDD", size: .5 } });
s.addText(ARMS.map(([a, n], i) => ({ text: `${n}: ${avg(of(reps, a), x => x.seconds).toFixed(0)} sn, ${Math.round(avg(of(reps, a), x => x.output_tokens))} çıktı token`, options: { breakLine: i < 2 } })), { x: 9.4, y: 1.8, w: 3.4, h: 3, fontSize: 15, color: "333333", isTextBox: true, valign: "top", paraSpaceAfter: 14 });

s = slide("Görev bazında: mahlas, proxy ile neredeyse birebir");
const names = [...new Set(reps.map(x => x.exercise))].sort();
const cell = (a, n) => of(reps, a).filter(x => x.exercise === n).map(x => `${x.passed}/${x.total}`).join("  ");
table(s, [["Görev (3 tekrar)", ...ARMS.map(a => a[1])], ...names.map(n => [n, ...ARMS.map(([a]) => cell(a, n))])], { fontSize: 13, rowH: .38, colW: [2.7, 3.2, 3.2, 3.2] });
note(s, "Proxy kollarındaki düşüşler aynı görevlerde ortak: talimatta yazmayan hata metinleri ve sabit isimler (Exercism ezberi). Nedeni henüz belirlenmedi.", 5.9, 1);

s = slide("İlk tam koşu: 34 görev, tek deneme");
table(s, [["", "Düz Claude", "mahlas"], ["Çözülen görev", solved(of(first, "direct")), solved(of(first, "mahlas"))], ["Geçen test", ...["direct", "mahlas"].map(a => `${sum(of(first, a), x => x.passed)} / ${sum(of(first, a), x => x.total)}`)]], { colW: [4.3, 4, 4] });
note(s, "Bu koşuda proxy kolu yoktu, bu yüzden 31'e 27 farkı tek başına takma ada bağlanamaz. Üç kollu tekrar farkın kurulumdan geldiğini gösteriyor. mahlas burada yalnızca kurallarla taradı.", 3.2);

s = slide(`Kendi projemde karakterlerin ${hid} kadarı değişti, hassas geçiş sızmadı`);
table(s, [["Dosya", "Değişen karakter", "Dokunulan satır", "Hassas geçiş", "Sızan"], ...Object.entries(X).map(([n, f]) => [n, pct(f.hidden_chars, f.chars), `${f.touched_lines}/${f.lines}`, f.sensitive, f.leaked])], { colW: [4.3, 2, 2, 2, 2] });
note(s, "Hiçbir terim elle yazılmadı. İsimler, API anahtarı, veritabanı parolası, IP, telefon ve IBAN gizlendi. Liste benim yazdığım test projesine aittir, bağımsız bir sızıntı ölçümü değildir.", 5.2);

s = slide("Büyük refactor görevinde üç kol da tüm testleri geçti");
table(s, [["Kol", "Gizli test (3 koşu)", "Ortalama süre (sn)", "Ortalama çıktı token", "Gönderilen hassas eşleşme"], ...ARMS.map(([a, n]) => { const r = of(own, a); return [n, r.map(x => `${x.passed}/${x.total}`).join("  "), avg(r, x => x.seconds).toFixed(0), Math.round(avg(r, x => x.output_tokens)), a === "mahlas" ? sum(r, x => x.audit_leaks) : "her şey açık"]; })], { colW: [2.9, 2.8, 2.1, 2.1, 2.4] });
note(s, "Görev sipariş sisteminin çoğunu yeniden yazdırıyor (yeni Money tipi, dataclass'lar, sipariş durumları, rapor).", 3.7);

s = slide("Kör değerlendirmede iki kolun kodu arasındaki fark küçük çıktı");
table(s, [["Konu", "Düz Claude", "mahlas"], ["Money tür denetimi", "float ve bool kabul ediliyor", "int dışını reddediyor"], ["3 * fiyat", "TypeError", "çalışıyor"], ["Tutar erişimi", ".amount (property)", "amount_str() (metot)"], ["README", "daha ayrıntılı", "daha kısa"], ["Uydurma veya bozuk isim", "yok", "yok"]], { colW: [3.5, 4.4, 4.4] });
note(s, "Ayrı bir Claude oturumu, hangi klasörün hangi kol olduğunu bilmeden kodu okudu (bir koşu çifti, kod çalıştırılmadı). Hüküm: davranış sağlamlığında mahlas, dokümantasyonda düz Claude biraz önde. İki çözümde de miktar doğrulaması yok.", 4.4);

s = slide("Bu çalışmada kapanan açıklar ve sıradaki adımlar");
const cols = [["Kapandı", ["\"Pied Piper\" sızıntısı: bitişik, boşluklu, tireli ve alt çizgili yazımlar birlikte gizleniyor", "Faturalama başlığı artık değiştirilmiyor"]], ["Açık", ["Proxy kurulumunda başarı neden düşüyor? CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC açık/kapalı denenmeli", "Daha büyük, başkasının yazdığı bir projede sızıntı ölçümü", "İkinci yerel model, etkileşimli oturum, gerçek Codex testi"]]];
cols.forEach(([h, items], i) => { const x = .5 + i * 6.3; s.addShape(p.ShapeType.rect, { x, y: 1.5, w: 6, h: 4.8, fill: { color: "F1F5F5" }, line: { color: "F1F5F5" } }); s.addText(h, { x: x + .25, y: 1.65, w: 5.5, h: .6, fontSize: 22, bold: true, color: "14333B", isTextBox: true }); s.addText(items.map((t, j) => ({ text: t, options: { bullet: true, breakLine: j < items.length - 1 } })), { x: x + .25, y: 2.4, w: 5.5, h: 3.7, fontSize: 16, color: "333333", isTextBox: true, valign: "top", paraSpaceAfter: 12 }); });
p.writeFile({ fileName: path.join(__dirname, "mahlas-benchmark.pptx") }).then(() => console.log("ok"));
