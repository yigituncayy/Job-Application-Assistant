// The last-resort submit finder: every pattern, every lazy-scroll pass and the
// strong-href fallback have already failed, so the only remaining question is
// structural -- does the application root own a submit control?
const {El, run} = require('./formstub.js');

let fails = 0;
const check = (name, condition, detail) => {
  console.log(`    ${condition ? 'OK  ' : 'HATA'} ${name}${detail ? '  ' + detail : ''}`);
  if (!condition) fails++;
};

{ // marked application root, bare "Send"
  const send = El({
    text: 'Send', type: 'submit',
    attrs: {'data-testid': 'submit-application-form-button'},
    rect: {top: 780, left: 0, width: 320, height: 48},
  });
  const form = El({
    tag: 'form', id: 'offer-application-form',
    attrs: {'data-eaa-application-root': '1'},
    kids: [
      El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'}),
      El({tag: 'input', type: 'tel'}), El({tag: 'input', type: 'file'}), send,
    ],
  });
  const label = run([form]);
  check('Send bulundu', label === 'Send', JSON.stringify(label));
  check('Send isaretlendi', send.attrs['data-eaa-form-submit'] === '1');
}

{ // outside the marked root nothing is a candidate, however it is named
  const outside = El({text: 'Apply', attrs: {'data-cy': 'apply-button'}});
  const send = El({text: 'Send', type: 'submit'});
  const form = El({
    tag: 'form', attrs: {'data-eaa-application-root': '1'},
    kids: [El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'}), send],
  });
  run([outside, form]);
  check('kok disindaki Apply secilmedi', outside.attrs['data-eaa-form-submit'] === undefined);
  check('kok icindeki Send secildi', send.attrs['data-eaa-form-submit'] === '1');
}

{ // no marked root: a two-field newsletter is below the bar, a real form is not
  const subscribe = El({text: 'Subscribe', type: 'submit'});
  const newsletter = El({
    tag: 'form',
    kids: [El({tag: 'input', type: 'email'}), El({tag: 'input', type: 'text'}), subscribe],
  });
  const label = run([newsletter]);
  check('bulten formu reddedildi', !label && subscribe.attrs['data-eaa-form-submit'] === undefined,
    JSON.stringify(label));
}

{ // no marked root, but an unmistakable application form
  const send = El({text: 'Gönder', type: 'submit'});
  const form = El({
    tag: 'form',
    kids: [
      El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'}),
      El({tag: 'input', type: 'tel'}), El({tag: 'input', type: 'file'}),
      El({tag: 'textarea'}), send,
    ],
  });
  const label = run([form]);
  check('isaretsiz sayfada dolu form kabul edildi', label === 'Gönder', JSON.stringify(label));
}

{ // dangerous neighbours never win
  const bad = ['Cancel', 'Back', 'Remove', 'Withdraw application', 'Upload resume',
    'Save draft', 'Sign in', 'Search'];
  const buttons = bad.map(text => El({text, type: 'submit'}));
  const form = El({
    tag: 'form', attrs: {'data-eaa-application-root': '1'},
    kids: [El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'})].concat(buttons),
  });
  const label = run([form]);
  check('hicbir tehlikeli buton secilmedi',
    !label && buttons.every(b => b.attrs['data-eaa-form-submit'] === undefined),
    JSON.stringify(label));
}

{ // accentgroupe.com: the submit succeeded and relabelled itself in place
  const done = El({
    text: 'Submitted', type: 'submit',
    rect: {top: 700, left: 0, width: 320, height: 48},
  });
  const form = El({
    tag: 'form', attrs: {'data-eaa-application-root': '1'},
    kids: [
      El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'}),
      El({tag: 'input', type: 'tel'}), done,
    ],
  });
  const label = run([form]);
  check('gonderilmis buton yeniden tiklanmadi',
    !label && done.attrs['data-eaa-form-submit'] === undefined, JSON.stringify(label));
}

{ // the same state in the other languages the bot meets
  for (const text of ['Sent', 'Gönderildi', 'Sollicitatie verzonden', 'Bewerbung gesendet']) {
    const done = El({text, type: 'submit'});
    const form = El({
      tag: 'form', attrs: {'data-eaa-application-root': '1'},
      kids: [El({tag: 'input', type: 'text'}), El({tag: 'input', type: 'email'}), done],
    });
    const label = run([form]);
    check(`"${text}" durum olarak reddedildi`,
      !label && done.attrs['data-eaa-form-submit'] === undefined, JSON.stringify(label));
  }
}

console.log(fails === 0 ? '\n  TUM KONTROLLER GECTI' : `\n  ${fails} KONTROL BASARISIZ`);
process.exit(fails === 0 ? 0 : 1);
