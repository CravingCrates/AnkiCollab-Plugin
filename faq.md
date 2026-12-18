# Frequently Asked Questions

- [Frequently Asked Questions](#frequently-asked-questions)
  - [General](#general)
  - [Subscriber](#subscriber)
  - [Maintainer](#maintainer)

## General

<details close>
<summary><b>Does AnkiCollab handle multiple profiles?</b></summary>
AnkiCollab does not currently respect separate Anki profiles. If you subscribe to a deck on one profile, then switch to another, it will redownload the fresh deck. A workaround for this is to disable the addon. <code>Tools → Add-ons → Select AnkiCollab → Toggle Enabled</code>
</details>

<details close>
<summary><b>Is AnkiCollab going to affect my card scheduling or review data?</b></summary>
No. AnkiCollab should not affect card scheduling. If you opt in, AnkiCollab will read your review data and provide the maintainers with statistics to help them improve the deck.
  If you feel like AnkiCollab changed the review history, please revert to a backup and reach out for assistance.
</details>

<details close>
<summary><b>Does media get stored on AnkiCollab? How do subscribers get deck media?</b></summary>
AnkiCollab automatically up- and downloads media files that are attached to your cards.

Files that are imported by a notetype (such as scripts or CSS) are handled separately from note media. See *How do I include scripts, CSS or other static files in my notetype?* under Maintainer.

Images that are used **only** in the deck description on the website are currently not uploaded or managed by AnkiCollab. To make sure such an image is uploaded, also reference it somewhere that is picked up by the media upload, such as a note or the notetype, and then click **Upload missing media**.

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
  If you want to protect personal tags from being up- / or downloaded to the shared AnkiCollab Deck, you need to move them into a Tag called <code>AnkiCollab_Personal</code>.<br><br>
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
- A dialog with a checkbox for every field of the notetype will open. you can choose every field you want to protect or select the top checkbox to protect every field.

![Protect Fields Dialog with arrow to tag checkbox](https://i.imgur.com/SUYumAe.png)
<br>
- Pressing `Save` will add the needed tags and your content is going to be protected from AnkiCollab updates. Note that this only applies to the notes you selected.
- To protect all tags of the selected notes, choose the `Protect Tags` checkbox.
- If you want to protect specific tags only, you need to add them to the AnkiCollab addon configuration (case sensitive). Tags that are routinely added to notes by Anki automatically (`marked`, `missing-media` and `leech`) are present there by default.

Additionally, it's worth noting that certain fields may already be protected by the maintainers on the website. This is often the case for "personal" fields designed for individual customization. If you're unsure whether a field is protected, or if you're a maintainer looking to protect fields for all users, you can check and adjust these settings in the Deck Settings on the website.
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
<summary><b>I get this Error: "Please only use notetypes that the maintainer added"!?</b></summary>
The maintainer can choose to not allow new notetype creation. If that is the case, you can only suggest notes with notetypes that already exist in the deck. That way, the maintainer can be sure that subscribers only upload notes with correct notetypes (e.g. to prevent flooding of the deck with slightly different versions of notetypes).
</details>

## Maintainer

<details close>
<summary><b>How do I delete a deck?</b></summary>
You can delete a deck by going to the Manage Decks option on the side-bar → select your deck in the page for the deck you are maintaining → at the bottom of the page you will have the option to delete the deck
</details>

<details close>
<summary><b>How do I make a deck publically available?</b></summary>
Your deck is private (unlisted) by default when you upload it, users can only subscribe if you share the subscription key with them.

To make your deck publicly available, go to the Manage Decks option on the side-bar → select your deck in the page for the deck you are hosting → you will have a checkbox to make the deck public by simply clicking that checkbox. Users can then see your deck in the <a href="https://www.ankicollab.com/decks">Explore Decks</a> tab on the side-bar.
</details>

<details close>
<summary><b>How do I put a description on the Deck Browser page on AnkiCollab?</b></summary>
When you initially publish a deck, the deck description is also uploaded and can be seen on AnkiCollab's deck browser page. If you want to change it, you can go to the Manage Decks option on the side-bar → select your deck in the page for the deck you are maintaining → you will have the option to Update deck description. Keep in mind deck description is written using HTML (as is most things within anki) so you can style it accordingly.
</details>

<details close>
<summary><b> How can I inform my Subscribers about changes?</b></summary>
This can be done by publishing a changelog message. To publish a changelog message, you simply have to go to the Manage Decks option on the website side-bar → select your deck in the page for the deck you are maintaining → Add a changelog message as well as view your previous changelog messages (if you published any) and press `Save all changes`.
<br>
<img src="https://i.imgur.com/zsOHpPr.png" width="50%">

<br/><br/>
And subscribers will see a popup that lists all changes that occurred since they last updated:
<img src="https://i.imgur.com/mpzDCEB.png" width="50%">
</details>

<details close>
  <summary><b>How can I add new changelog messages from within the Anki Desktop App?</b></summary>
Here's how it works:

1. **Log In and Open the Deck Browser**: Ensure that you are logged in to your AnkiCollab account from within the Anki Desktop app.

2. **Deck Selection**: To access this feature, you must be a maintainer of the deck. Right-click on the deck of your choice in the Deck Browser to open the context menu.

3. **"Add new Changelog" Option**: After right-clicking on the deck, you'll notice a new option: "Add new Changelog." Click on it to proceed.

4. **Update Your Changelog**: A user-friendly interface will appear, allowing you to enter your changelog details quickly and efficiently. Describe the changes, updates, and improvements you've made to the deck.

5. **Save and Share**: Once you're satisfied with the changelog, hit the "Publish" button to store your changes. Your changelog will be updated instantly on the website and synced with other users.

This new capability eliminates the need to navigate to the Anki website separately to manage your deck changelogs. Simplify your workflow and focus on creating outstanding study materials!
</details>

<details close>
<summary><b>How do I change the deck name on AnkiCollab?</b></summary>
The only way to do that currently is by messaging the Discord group with your request here: https://discord.com/invite/9x4DRxzqwM 
Keep in mind that when you change the deck name on AnkiCollab, you will also have to change your deck name locally. All your subscribers must also change their deck name locally to receive changes.
</details>

<details close>
<summary><b>How can I let subscribers customise my notetype's styling or templates?</b></summary>
Add a <code>USER_CUSTOMISATION</code> comment at the end of the notetype's Styling (<code>/* USER_CUSTOMISATION */</code>) and of each card template (<code>&lt;!-- USER_CUSTOMISATION --&gt;</code>), then publish the change. Subscribers can then add their own CSS and template content below the marker and it will survive deck updates. See <i>Can I customise a notetype's styling or card templates without updates overwriting it?</i> under Subscriber.<br><br>
Anything below the marker in your own copy is treated as yours too: it is never uploaded when you publish or suggest changes, so you can keep personal tweaks there without them reaching your subscribers. Changes you want subscribers to receive need to go above the marker.
</details>

<details close>
<summary><b>How do I include scripts, CSS or other static files in my notetype?</b></summary>
If your notetype's templates or styling import an external file (e.g. a `_script.js` or `_style.css`), AnkiCollab uploads it together with the notetype when you publish, and subscribers receive it on their next sync. There are two rules:

- The filename must **start with an underscore** (`_`), like Anki's own convention for files that aren't tied to a specific note. Files without the leading underscore are not treated as notetype files.
- Only the **deck owner** can upload new notetype files, since they are the only one who can edit notetypes on the website.

*Note: this requires a plugin version that supports static notetype media (Beta 2026.11.08 or newer).*

**How do I update a script or stylesheet that my notetype already imports?** AnkiCollab can't track content changes inside external files on your disk. If you edit `_script.js` in place, the change will **not** be uploaded or reach your subscribers. To publish a change, give the file a new name:

1. Edit the file and **rename it**, keeping the leading underscore (e.g. `_script.js` → `_script_v2.js`).
2. Update your local Anki templates so they reference the new filename.
3. Go to the AnkiCollab website, paste in the updated template (including the new file reference) and save your changes.
4. Back in Anki, click **Upload missing media** in the gear menu (⚙) on the deck overview.

Subscribers then receive the new file and the updated notetype (which now imports `_script_v2.js` instead of the outdated file) on their next sync.
</details>

<details close>
<summary><b>How do I auto-approve my own changes?</b></summary>
When you suggest a change or a new note, tick <b>Approve automatically (maintainers only)</b> in the dialog and it skips review. This applies to that suggestion only, so you can auto-approve small fixes and still send bigger changes through review.<br><br>
To have the box ticked by default for a deck, go to <code>AnkiCollab → Settings</code> and tick the deck under <b>Auto-approve changes (maintainers only)</b>. You can still untick it in the dialog for any one suggestion.<br><br>
This only works on decks you maintain. On any other deck the box has no effect, and your suggestion goes to the deck's maintainers for review as usual.
</details>

<details close>
<summary><b>How do I add my friends as maintainers for my deck on AnkiCollab?</b></summary>
Here's how it works:

1. Go to the **AnkiCollab website** and log in with the account that hosts the deck you want to add maintainers to.

2. Click on the **Manage Decks** option in the side-bar and select the wanted deck from the deck page.

3. On the left side, you will find a big button that says **Maintainers**.

4. After clicking it, a list of current maintainers for the deck will be displayed, along with an **input box to add the username of new maintainers**.

5. **Add the username** of any friend you want to give maintaining rights to into the input box and  **hit Enter**.

Once your friend logs in to the AnkiCollab website using their username, they will be able to see open suggestions in the [Review Changes](https://www.ankicollab.com/reviews) tab of the side-bar.<br /><br />
  
Please note that maintainers do not have full access to your deck. The Deck management tab on the side-bar is only ever available for the account hosting the deck.

So certain actions, such as updating the description, deleting the deck or adding more maintainers, can only be performed by the host account.

If you wish to share host privileges with others, you need to share the account credentials with them.

Here's how the relevant parts of the Website look like:
![Maintainer_DeckSelectScreen-Maintainers with blue box](https://i.imgur.com/8Cht8e9.png)
This is your central Deck Management screen.<br>
![Add Maintainers with blue arrows](https://i.imgur.com/FHKFsNM.png)
This is the list of all accounts with maintainer privileges. Attentive eyes may spot a very great guy.
</details>

If you have a question that hasn't been answered in this FAQ, please reach out to us on [Discord](https://discord.com/invite/9x4DRxzqwM) and we will try our best to help you :)

