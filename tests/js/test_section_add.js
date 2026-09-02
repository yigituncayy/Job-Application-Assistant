// Workday's "My Experience" page: four repeatable sections, each rendered as
// a heading and a single bare "Add" button, with no controls at all until one
// is pressed.
//
// Work Experience was the only section whose expander walked up from the
// button to its heading, so it opened; Education needed a button literally
// named "Add education" and Languages needed an existing language control to
// anchor on. Neither existed, so the applicant's degree and languages were
// never entered on a form that says in bold that an incomplete profile loses
// the opportunity.
const {El, run} = require('./formstub.js');

let fails = 0;
const check = (name, condition, detail) => {
  console.log(`    ${condition ? 'OK  ' : 'HATA'} ${name}${detail ? '  ' + detail : ''}`);
  if (!condition) fails++;
};

function section(heading, addText, top) {
  const add = El({
    text: addText, type: 'button',
    rect: {top: top + 60, left: 0, width: 90, height: 36},
  });
  const box = El({
    tag: 'div',
    kids: [
      El({tag: 'h3', text: heading, rect: {top, left: 0, width: 400, height: 24}}),
      El({tag: 'p', text: 'Please review and complete this section thoroughly.'}),
      add,
    ],
  });
  return {box, add};
}

function myExperiencePage() {
  const work = section('Work Experience', 'Add', 100);
  const education = section('Education', 'Add', 300);
  const languages = section('Languages', 'Add', 500);
  const skills = section('Skills', 'Add', 700);
  const root = El({
    tag: 'form',
    attrs: {'data-eaa-application-root': '1'},
    kids: [work.box, education.box, languages.box, skills.box],
  });
  return {root, work, education, languages, skills};
}

function tagged(page) {
  const names = ['work', 'education', 'languages', 'skills'];
  return names.filter(
    name => page[name].add.attrs['data-eaa-repeat-add'] !== undefined
  );
}

{ // each section's own bare Add, and no other
  for (const [wanted, expected] of [
    ['work_history', 'work'],
    ['education', 'education'],
    ['languages', 'languages'],
  ]) {
    const page = myExperiencePage();
    const found = run([page.root], wanted);
    const marked = tagged(page);
    check(`${wanted}: bulundu`, found === true);
    check(`${wanted}: dogru buton`, marked.length === 1 && marked[0] === expected,
      JSON.stringify(marked));
  }
}

{ // a button that names its own section still wins
  const page = myExperiencePage();
  page.education.add.innerText = 'Add Education';
  page.education.add.textContent = 'Add Education';
  const found = run([page.root], 'education');
  check('adli buton', found === true && tagged(page)[0] === 'education');
}

{ // no matching section at all -> nothing is tagged, nothing is clicked
  const only = section('References', 'Add', 100);
  const root = El({
    tag: 'form', attrs: {'data-eaa-application-root': '1'}, kids: [only.box],
  });
  const found = run([root], 'education');
  check('alakasiz bolum isaretlenmedi',
    found === false && only.add.attrs['data-eaa-repeat-add'] === undefined);
}

{ // a hidden Add is not a way to open anything
  const page = myExperiencePage();
  page.education.add.hidden = true;
  const found = run([page.root], 'education');
  check('gizli buton secilmedi',
    found === false && tagged(page).length === 0, JSON.stringify(tagged(page)));
}

{ // localized Add buttons
  for (const word of ['Hinzufügen', 'Toevoegen', 'Ajouter', 'Ekle', 'Dodaj', 'Agregar']) {
    const work = section('Work Experience', 'Add', 100);
    const education = section('Ausbildung', word, 300);
    const root = El({
      tag: 'form', attrs: {'data-eaa-application-root': '1'},
      kids: [work.box, education.box],
    });
    const found = run([root], 'education');
    check(`${word}`, found === true
      && education.add.attrs['data-eaa-repeat-add'] === 'education'
      && work.add.attrs['data-eaa-repeat-add'] === undefined);
  }
}

if (fails) {
  console.log(`\n  ${fails} KONTROL BASARISIZ`);
  process.exit(1);
}
console.log('\n  TUM KONTROLLER GECTI');
