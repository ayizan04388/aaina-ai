// Aaina ke OTP email. Ye code script.google.com par chalta hai, Render par nahi.
// Secret yahan nahi likha: setup() use bana kar Script properties mein rakhta hai.

function setup() {
  const props = PropertiesService.getScriptProperties();
  if (!props.getProperty('MAIL_SECRET')) {
    props.setProperty('MAIL_SECRET', (Utilities.getUuid() + Utilities.getUuid()).replace(/-/g, ''));
  }
  console.log('Setup ho gaya. Aaj itni email bhej sakte hain: ' + MailApp.getRemainingDailyQuota());
}

function doPost(e) {
  let ok = false;
  try {
    const data = JSON.parse(e.postData.contents);
    const secret = PropertiesService.getScriptProperties().getProperty('MAIL_SECRET');
    const to = String(data.to);
    const code = String(data.code);
    if (secret && data.secret === secret &&
        /^[a-z0-9._%+-]{1,64}@[a-z0-9.-]{1,185}$/.test(to) && /^([0-9]{6})?$/.test(code)) {
      const subject = code ? code + ' is your Aaina code' : 'You already have an Aaina account';
      const text = code
        ? 'Your Aaina code is ' + code + '\n\n' +
          'It works for 10 minutes. Never share it with anyone.\n' +
          "If you didn't ask for this code, ignore this email."
        : 'Someone tried to create an Aaina account with this email, but you already have one. ' +
          "Log in, or use 'Forgot password' to set a new password.";
      MailApp.sendEmail(to, subject, text, { name: 'Aaina AI' });
      ok = true;
    }
  } catch (err) {
    console.error('Email nahi gaya: ' + err.name);
  }
  return ContentService.createTextOutput(JSON.stringify({ ok: ok }))
    .setMimeType(ContentService.MimeType.JSON);
}
