# Frequently Asked Questions

- [Frequently Asked Questions](#frequently-asked-questions)
  - [General](#general)
  - [Subscriber](#subscriber)
  - [Maintainer](#maintainer)

## General

<details close>
<summary><b>Does AnkiCollab handle multiple profiles?</b></summary>
Yes. Your login, subscriptions and settings are stored separately for each Anki profile, so a deck you subscribe to on one profile is not downloaded on another. You need to log in once on every profile you want to use with AnkiCollab.<br><br>
Profiles are recognized by their name. If you rename a profile in Anki, AnkiCollab treats it as a new one, and you have to log in and set up your subscriptions again.
</details>

<details close>
<summary><b>Is AnkiCollab going to affect my card scheduling or review data?</b></summary>
No. AnkiCollab should not affect card scheduling. If you opt in, AnkiCollab will read your review data and provide the maintainers with statistics to help them improve the deck.
  If you feel like AnkiCollab changed the review history, please revert to a <a href="https://docs.ankiweb.net/manual/backups">backup</a>. AnkiCollab creates a backup of your collection before it installs an update. If you are unsure whether your backup was successful and you need assistance, please reach out to us on <a href="https://discord.com/invite/9x4DRxzqwM">Discord</a> and we will try our best to help you.
</details>

<details close>
<summary><b>What review data is shared, and how do I change my mind?</b></summary>
Sharing is optional and decided per deck. If the maintainers enabled statistics for a deck, AnkiCollab asks you once whether you want to share your review data. Nothing is uploaded unless you agree.<br><br>

If you agree, the retention, lapse and repetition counts of each note, the deck names and an identifier for each note are uploaded. The data is linked to your AnkiCollab account, but the maintainers only see the statistics, not your username. For details, see the <a href="https://www.ankicollab.com/privacy">Privacy Policy</a>.

To change your decision, go to `AnkiCollab → Manage Subscriptions`, click the `···` button next to the deck, choose `Configure` and change the checkbox under **Review data**. Turning it off stops new uploads and schedules the data you already shared for deletion, which is completed within 24 hours.
</details>

<details close>
<summary><b>Does media get stored on AnkiCollab? How do subscribers get deck media?</b></summary>
AnkiCollab automatically up- and downloads media files that are attached to your cards.

Files that are imported by a notetype (such as scripts or CSS) are handled separately from note media. See *How do I include scripts, CSS or other static files in my notetype?* under Maintainer.

Images that are used **only** in the deck description on the website are currently not uploaded or managed by AnkiCollab. To make sure such an image is uploaded, also reference it somewhere that is picked up by the media upload, such as a note or the notetype, and then click **Upload Missing Media**.

For more information, see the <a href="https://github.com/CravingCrates/AnkiCollab-Plugin/blob/main/getting_started_maintainer.md">getting started maintainer</a> document.

</details>

<details close>
<summary><b>How are deck settings handled?</b></summary>
Deck settings — learning steps, new card limits, maximum interval, etc. — are not uploaded when publishing a deck. When a subscriber downloads a deck, their default deck options are assigned. If you want a subscriber to use specific settings, make a note of them in the deck description.
</details>

<details close>
<summary><b>Can I change the name of the deck in my collection?</b></summary>
  Yes, you can rename the uploaded deck and move it around as much as you want. 
  Please note that this does not apply to subdecks of your uploaded deck. Subdecks are required to follow the exact layout from the server. This is necessary for the system to understand where changes are supposed to go and make subdecks possible in the first place. Sorry for the inconvenience.
</details>

## Subscriber

<details close>
<summary><b>Can I have personal Tags on shared decks?</b></summary>
Yes!<br />
  If you want to protect personal tags from being uploaded to or overwritten by the shared AnkiCollab Deck, you need to move them into a Tag called <code>AnkiCollab_Personal</code>.<br><br>
  <img src="https://i.imgur.com/j9EsC7M.png" width="30%"><br>
  That way, all tags inside the <code>AnkiCollab_Personal</code> Tree are left untouched by AnkiCollab. Please make sure you copy and paste this exact format. Upper- and lowercase matters!
</details>
<details close>
<summary><b>Can I protect certain notes, fields or tags from being updated?</b></summary>
Yes, you can safeguard specific fields within individual notes to prevent them from being updated. This is particularly useful if you want certain information to remain constant, despite updates. Safeguarding content is achieved through tags with a specific syntax.<br>AnkiCollab offers an option to manage those tags:
<br><br>
  
- Select any amount of notes of the same notetype in the browser
- Right-click → choose `AnkiCollab: Protect fields of note(s)`
  
![Context Menu - Protect Fields](https://i.imgur.com/rZHm1XR.png)
<br>
- A dialog with a checkbox for every field of the notetype will open. You can choose every field you want to protect or select the top checkbox to protect every field.

![Protect Fields Dialog with arrow to tag checkbox](https://i.imgur.com/SUYumAe.png)
<br>
- Pressing `Save` will add the needed tags and your content is going to be protected from AnkiCollab updates. Note that this only applies to the notes you selected.
- To protect all tags of the selected notes, choose the `Protect Tags` checkbox.
- To remove the protection again, open the same dialog, uncheck the fields and press `Save`.
- If you want to protect specific tags only, move them into the `AnkiCollab_Personal` tag as described above. Tags that are routinely added to notes by Anki automatically (`marked`, `missing-media` and `leech`) are protected by default.

Additionally, it's worth noting that certain fields may already be protected by the maintainers on the website. This is often the case for "personal" fields designed for individual customization. If you're unsure whether a field is protected, ask the maintainers of the deck. If you host the deck and want to protect fields for all users, go to the Manage Decks option on the side-bar → select the notetype in the **Notetypes** table → check the fields under <i>Protect specific fields from being updated</i> and save your changes.
</details>
<details close>
<summary><b>Can I customise a notetype's styling or card templates without updates overwriting it?</b></summary>
Yes. When a deck updates, AnkiCollab replaces the notetype's Styling and card templates with the deck's version, but anything you put below a <code>USER_CUSTOMISATION</code> marker is kept.<br><br>

- In the Styling, the marker is a CSS comment:

```css
/*
USER_CUSTOMISATION
Anything below this comment is yours and won't be changed by deck updates.
*/
```

- In the Front and Back templates, it's an HTML comment:

```html
<!--
USER_CUSTOMISATION
Anything below this comment is yours and won't be changed by deck updates.
-->
```

Put your own CSS or template additions below the marker and leave the comment itself in place. The American spelling <code>USER_CUSTOMIZATION</code> works too. Anything above the marker belongs to the deck and will be updated as usual.<br><br>
If the deck already ships a marker, put your content below that one rather than adding a second. If it doesn't, you can add the marker yourself at the very end of the Styling or template, and AnkiCollab will keep it and your content at the end after each update.
</details>
<details close>
<summary><b>I get this Error: "Please only use notetypes added by the maintainer"!?</b></summary>
The maintainer can choose to not allow new notetype creation. If that is the case, you can only suggest notes with notetypes that already exist in the deck. That way, the maintainer can be sure that subscribers only upload notes with correct notetypes (e.g. to prevent flooding of the deck with slightly different versions of notetypes).
</details>
<details close>
<summary><b>Why is the button in the editor called "Suggest new note", or greyed out?</b></summary>
The AnkiCollab buttons in the editor show whether a note is already part of the deck on AnkiCollab:

- `AC: Suggest changes`: The note is on AnkiCollab, and you can suggest your edits.
- `AC: Suggest new note`: The note is not on AnkiCollab yet. Clicking the button suggests it as a new note.
- If the buttons are greyed out, the note was deleted from the deck on AnkiCollab, or it isn't in a deck you are subscribed to (for example a copy in a personal deck). Hover over the button to see which one applies.

The `Open` button next to it opens the note on the website. It is only available for notes that are on AnkiCollab.
</details>
<details close>
<summary><b>How can I see which of my notes are on AnkiCollab?</b></summary>
In the browser, right-click the column headers and add the <b>AnkiCollab</b> column. It shows <code>Yes</code>, <code>No</code>, <code>Deleted</code> or <code>Unknown</code> for every note, based on your last update. Notes outside your subscribed decks show <code>No</code>.<br><br>

You can also search for these notes with `ankicollab:yes`, `ankicollab:no`, `ankicollab:deleted` and `ankicollab:unknown`, and combine them with other search terms, e.g. `deck:Geography ankicollab:no` to find notes you haven't suggested yet.

To see the status while you study, go to `AnkiCollab → Settings`, check `Show whether a card is on AnkiCollab during review` and press `Save Settings`. A small label at the top of the card then shows whether it is on AnkiCollab, not on AnkiCollab or deleted from AnkiCollab.
</details>
<details close>
<summary><b>How do I find out what happened to my suggestions?</b></summary>
Choose <code>AnkiCollab → Notifications</code> in Anki to see whether your suggestions were accepted or declined, including any feedback the maintainers left for you. <code>AnkiCollab → My Impact</code> shows a summary of all your suggestions.
</details>
<details close>
<summary><b>How do I unsubscribe from a deck?</b></summary>
Go to <code>AnkiCollab → Manage Subscriptions</code>, click the <code>···</code> button next to the deck and choose <code>Delete</code>. The deck and your progress stay in your collection, you just won't receive updates anymore. If you shared review data for this deck, you are asked whether it should be deleted as well.
</details>

## Maintainer

<details close>
<summary><b>How do I delete a deck?</b></summary>
You can delete a deck by going to the Manage Decks option on the side-bar → select your deck in the page for the deck you are maintaining → at the bottom of the page, under <b>Danger Zone</b>, you will have the option to delete the deck. This is permanent and only possible for the account hosting the deck.
</details>

<details close>
<summary><b>How do I make a deck publicly available?</b></summary>
Your deck is private (unlisted) by default when you upload it, users can only subscribe if you share the subscription key with them.

To make your deck publicly available, go to the Manage Decks option on the side-bar → select your deck in the page for the deck you are hosting → uncheck <i>Unlisted Deck (not shown under Explore Decks)</i> and press <code>Save all Changes</code>. Users can then see your deck in the <a href="https://www.ankicollab.com/decks">Explore Decks</a> tab on the side-bar.
</details>

<details close>
<summary><b>How do I put a description on the Deck Browser page on AnkiCollab?</b></summary>
When you initially publish a deck, the deck description is also uploaded and can be seen on AnkiCollab's deck browser page. If you want to change it, you can go to the Manage Decks option on the side-bar → select your deck in the page for the deck you are maintaining → you will have the option to Update deck description. Keep in mind deck description is written using HTML (as is most things within anki) so you can style it accordingly. Below the description, you can also add custom CSS.
</details>

<details close>
<summary><b>How can I inform my Subscribers about changes?</b></summary>
This can be done by publishing a changelog message. To publish a changelog message, you simply have to go to the Manage Decks option on the website side-bar → select your deck in the page for the deck you are maintaining → Add a changelog message as well as view your previous changelog messages (if you published any) and press <code>Save all Changes</code>.
<br>
<img src="https://i.imgur.com/zsOHpPr.png" width="50%">

<br/><br/>
And subscribers will see a popup that lists all changes that occurred since they last updated:
<img src="https://i.imgur.com/mpzDCEB.png" width="50%">
</details>

<details close>
  <summary><b>How can I add new changelog messages from within the Anki Desktop App?</b></summary>
Here's how it works:

1. **Log In**: Ensure that you are logged in to your AnkiCollab account from within the Anki Desktop app.

2. **Deck Selection**: To access this feature, you must be a maintainer of the deck. Open the *Browse* window and right-click on the deck of your choice in the side-bar on the left to open the context menu.

3. **"Add new Changelog" Option**: After right-clicking on the deck, you'll notice a new option: "Add new Changelog." Click on it to proceed.

4. **Update Your Changelog**: A user-friendly interface will appear, allowing you to enter your changelog details quickly and efficiently. Describe the changes, updates, and improvements you've made to the deck.

5. **Save and Share**: Once you're satisfied with the changelog, hit the "Publish" button to store your changes. Your changelog will be updated instantly on the website and shown to your subscribers with their next update.

This eliminates the need to navigate to the AnkiCollab website separately to add changelogs. Simplify your workflow and focus on creating outstanding study materials!
</details>

<details close>
<summary><b>How do I change the deck name on AnkiCollab?</b></summary>
The only way to do that currently is by messaging the Discord group with your request here: https://discord.com/invite/9x4DRxzqwM 
You and your subscribers can name the deck in your own collections however you like. This does not affect the name on AnkiCollab.
</details>

<details close>
<summary><b>How can I let subscribers customise my notetype's styling or templates?</b></summary>
Add a <code>USER_CUSTOMISATION</code> comment at the end of the notetype's Styling (<code>/* USER_CUSTOMISATION */</code>) and of each card template (<code>&lt;!-- USER_CUSTOMISATION --&gt;</code>), then save the change on the website (Manage Decks → select the notetype). Subscribers can then add their own CSS and template content below the marker and it will survive deck updates. See <i>Can I customise a notetype's styling or card templates without updates overwriting it?</i> under Subscriber.<br><br>
Anything below the marker in your own copy is treated as yours too: it is never uploaded when you publish or suggest changes, so you can keep personal tweaks there without them reaching your subscribers. Changes you want subscribers to receive need to go above the marker.
</details>

<details close>
<summary><b>How do I include scripts, CSS or other static files in my notetype?</b></summary>
If your notetype's templates or styling import an external file (e.g. a <code>_script.js</code> or <code>_style.css</code>), AnkiCollab uploads it together with the notetype when you publish, and subscribers receive it on their next sync. There are two rules:

- The filename must **start with an underscore** (`_`), like Anki's own convention for files that aren't tied to a specific note. Files without the leading underscore are not treated as notetype files.
- Only the **deck owner** can upload new notetype files, since they are the only one who can edit notetypes on the website.

Supported are `.js` and `.css` files up to 1 MB and fonts (`.ttf`, `.otf`, `.woff`, `.woff2`) up to 3 MB.

*Note: this requires an up-to-date version of the add-on (November 2026 or newer).*

**How do I update a script or stylesheet that my notetype already imports?** AnkiCollab can't track content changes inside external files on your disk. If you edit `_script.js` in place, the change will **not** be uploaded or reach your subscribers. To publish a change, give the file a new name:

1. Edit the file and **rename it**, keeping the leading underscore (e.g. `_script.js` → `_script_v2.js`).
2. Update your local Anki templates so they reference the new filename.
3. Go to the AnkiCollab website, paste in the updated template (including the new file reference) and save your changes.
4. Back in Anki, click the gear icon next to your deck on the deck overview and select `AnkiCollab → Upload Missing Media`.

Subscribers then receive the new file and the updated notetype (which now imports `_script_v2.js` instead of the outdated file) on their next sync.
</details>

<details close>
<summary><b>How do I auto-approve my own changes?</b></summary>
When you suggest a change or a new note, tick <b>Approve automatically (maintainers only)</b> in the dialog and it skips review. This applies to that suggestion only, so you can auto-approve small fixes and still send bigger changes through review.<br><br>
To have the box ticked by default for a deck, go to <code>AnkiCollab → Manage Subscriptions</code>, click the <code>···</code> button next to the deck, choose <code>Configure</code> and check <b>Auto-approve changes by default (maintainers only)</b>. You can still untick it in the dialog for any one suggestion.<br><br>
The dialog still asks for the type of change and lets you add details, only the review on the website is skipped.<br><br>
This only works on decks you maintain. On any other deck the box has no effect, and your suggestion goes to the deck's maintainers for review as usual.
</details>

<details close>
<summary><b>How do I add my friends as maintainers for my deck on AnkiCollab?</b></summary>
Here's how it works:

1. Go to the **AnkiCollab website** and log in with the account that hosts the deck you want to add maintainers to.

2. Click on the **Manage Decks** option in the side-bar and select the wanted deck from the deck page.

3. Below the subscription key, you will find a big button that says **Maintainers**.

4. After clicking it, a list of current maintainers for the deck will be displayed, along with an **input box to add the username of new maintainers**.

5. **Add the username** of any friend you want to give maintaining rights to into the input box and  **hit Enter**.

Once your friend logs in to the AnkiCollab website using their username, they will be able to see open suggestions in the [Review Changes](https://www.ankicollab.com/reviews) tab of the side-bar.<br /><br />
  
Please note that maintainers do not have full access to your deck. They can review suggestions and publish changelog messages from within Anki, but the deck only appears under Manage Decks for the account hosting it.

So certain actions, such as updating the description, editing notetypes, deleting the deck or adding more maintainers, can only be performed by the host account. There is currently no way to share these host privileges with another account.

Here's how the relevant parts of the Website look like:
![Maintainer_DeckSelectScreen-Maintainers with blue box](https://i.imgur.com/8Cht8e9.png)
This is your central Deck Management screen.<br>
![Add Maintainers with blue arrows](https://i.imgur.com/FHKFsNM.png)
This is the list of all accounts with maintainer privileges. Attentive eyes may spot a very great guy.
</details>

<details close>
<summary><b>How can I see statistics for my deck?</b></summary>
Go to the Manage Decks option on the side-bar and click <b>Enable Stats</b> next to your deck. From then on, your subscribers are asked whether they want to share their review data. Once enough data has been uploaded, you can see it by clicking <b>Statistics</b>. The <b>Contributions</b> page next to it shows who contributed to your deck.
</details>

<details close>
<summary><b>Can I get notified on Discord about new suggestions?</b></summary>
Yes, the account hosting the deck can connect Discord channels:

1. In Discord, create a webhook in the settings of the channel (Integrations → Webhooks) and copy its URL. (Keep this URL confidential, anyone who knows it can post to the linked channel. If the URL was exposed, create a new webhook.)

2. On the AnkiCollab website, go to the Manage Decks option on the side-bar, select your deck and click on **Discord Webhooks**.

3. Click **Add webhook**, paste the URL and choose the events you want to be notified about. You can also receive a daily or weekly summary.

You can add up to 5 webhooks per deck. Use **Send test** to check whether a webhook works.
</details>

If you have a question that hasn't been answered in this FAQ, please reach out to us on <a href="https://discord.com/invite/9x4DRxzqwM">Discord</a> and we will try our best to help you :)

