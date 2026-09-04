// The DeepHealth/Recruitee screen that stopped a finished application.
//
// Every field was answered and the form's own submit was on screen, but it
// reads "Send" -- not "Send application" -- so no vocabulary matched it and
// the run raised action_not_found:
//
//   <button type="submit" data-testid="submit-application-form-button">Send</button>
//
// Structure identifies it even when the words do not.
const {El, run} = require('./formstub.js');

let fails = 0;
const check = (name, condition, detail) => {
  console.log(`    ${condition ? 'OK  ' : 'HATA'} ${name}${detail ? '  ' + detail : ''}`);
  if (!condition) fails++;
};

function recruiteeForm(extra) {
  const send = El({
    text: 'Send', type: 'submit',
    attrs: {'data-testid': 'submit-application-form-button'},
    rect: {top: 780, left: 0, width: 320, height: 48},
  });
  const form = El({
    tag: 'form', id: 'offer-application-form',
    attrs: {'data-eaa-application-root': '1'},
    kids: [
      El({tag: 'input', type: 'text', name: 'candidate.name'}),
      El({tag: 'input', type: 'email', name: 'candidate.email'}),
      El({tag: 'input', type: 'tel', name: 'candidate.phone'}),
      El({tag: 'input', type: 'file', name: 'candidate.cv'}),
      send,
    ].concat(extra || []),
  });
  return {form, send};
}

{ // the captured screen: the starter Apply sits in a hidden tab panel
  const {form, send} = recruiteeForm();
  const apply = El({text: 'Apply', type: 'button', attrs: {'data-cy': 'apply-button'}, hidden: true});
  const result = run([apply, form]);
  console.log('  [recruitee]', JSON.stringify(result));
  check('Send bulundu', result && result.found === true && result.text === 'Send');
  check('Send isaretlendi', send.attrs['data-eaa-fast-post-action'] === '1');
}

{ // a visible sticky "Apply" must not win once a real final action exists
  const {form, send} = recruiteeForm();
  const apply = El({
    text: 'Apply', type: 'button', attrs: {'data-cy': 'apply-button'},
    rect: {top: 40, left: 0, width: 200, height: 44},
  });
  const result = run([apply, form]);
  check('sticky Apply degil Send secildi',
    result.found === true && result.text === 'Send',
    JSON.stringify(result));
  check('Apply isaretlenmedi', apply.attrs['data-eaa-fast-post-action'] === undefined);
}

{ // a label in no vocabulary at all, found by structure alone
  const yolla = El({text: 'Yolla', type: 'submit', rect: {top: 760, left: 0, width: 200, height: 44}});
  const form = El({
    tag: 'form', attrs: {'data-eaa-application-root': '1'},
    kids: [El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'}), yolla],
  });
  const result = run([form]);
  check('sozlukte olmayan submit yapidan bulundu',
    result.found === true && result.text === 'Yolla', JSON.stringify(result));
}

{ // ...but a named Next outranks it: a step control is not the final action
  const yolla = El({text: 'Yolla', type: 'submit', rect: {top: 760, left: 0, width: 200, height: 44}});
  const next = El({text: 'Next', type: 'button', rect: {top: 700, left: 0, width: 160, height: 40}});
  const form = El({
    tag: 'form', attrs: {'data-eaa-application-root': '1'},
    kids: [El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'}), next, yolla],
  });
  const result = run([form]);
  check('cok adimli formda Next once', result.text === 'Next', JSON.stringify(result));
  check('yapisal submit secilmedi', yolla.attrs['data-eaa-fast-post-action'] === undefined);
}

{ // Turkish final action
  const gonder = El({text: 'Gönder', type: 'submit', rect: {top: 700, left: 0, width: 200, height: 44}});
  const form = El({
    tag: 'form',
    kids: [El({tag: 'input', type: 'text', name: 'ad'}), El({tag: 'input', type: 'email'}), gonder],
  });
  const result = run([form]);
  check('Gonder bulundu', result.found === true && result.text === 'Gönder', JSON.stringify(result));
}

{ // a newsletter form is not an application, and neither is site search
  const subscribe = El({text: 'Subscribe', type: 'submit'});
  const newsletter = El({tag: 'form', kids: [El({tag: 'input', type: 'email'}), subscribe]});
  const search = El({text: 'Search', type: 'submit'});
  const searchForm = El({tag: 'form', kids: [El({tag: 'input', type: 'text', name: 'q'}), search]});
  const result = run([newsletter, searchForm]);
  check('Subscribe tiklanacak hedef degil', subscribe.attrs['data-eaa-fast-post-action'] === undefined);
  check('Search tiklanacak hedef degil', search.attrs['data-eaa-fast-post-action'] === undefined);
  check('hicbir hedef bulunmadi', result.found !== true, JSON.stringify(result));
}

{ // a submit that has already fired is not a way forward
  const done = El({
    text: 'Submitted', type: 'submit',
    rect: {top: 760, left: 0, width: 320, height: 48},
  });
  const form = El({
    tag: 'form', attrs: {'data-eaa-application-root': '1'},
    kids: [El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'}), done],
  });
  const result = run([form]);
  check('Submitted yeniden tiklanmadi',
    result.found !== true && done.attrs['data-eaa-fast-post-action'] === undefined,
    JSON.stringify(result));
}

console.log(fails === 0 ? '\n  TUM KONTROLLER GECTI' : `\n  ${fails} KONTROL BASARISIZ`);
process.exit(fails === 0 ? 0 : 1);
