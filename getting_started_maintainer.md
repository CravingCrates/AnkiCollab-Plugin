# Getting Started - Maintainer

- [Getting Started - Maintainer](#getting-started---maintainer)
  - [Publishing a Deck](#publishing-a-deck)
    - [Signing Up for AnkiCollab](#signing-up-for-ankicollab)
    - [Adding a Deck to AnkiCollab](#adding-a-deck-to-ankicollab)
    - [Media Support](#media-support)
    - [Add Notes and Subdecks](#add-notes-and-subdecks)
    - [Edit Notetypes](#edit-notetypes)
  - [Handling Suggestions](#handling-suggestions)
    - [Content Changes](#content-changes)
    - [Tag Changes](#tag-changes)
    - [Card Deletion](#card-deletion)
  - [Auto Approve Changes](#auto-approve-changes)
  - [Credits](#credits)

Maintainers are the ones keeping AnkiCollab decks healthy, accurate, and updated. When subscribers suggest changes, maintainers accept or decline them.

## Publishing a Deck

By publishing a deck, you will be the sole maintainer and it will be associated with your username. You can add more maintainers by their username via the `Manage Decks` Tab on the Website. For more details on that, see the [FAQ](faq.md#maintainer) entry.

### Signing Up for AnkiCollab

Create an account by going to [AnkiCollab.com/signup](https://www.ankicollab.com/signup).

<img src="https://i.imgur.com/VPsLsk5.png" alt="The sign up page for AnkiCollab website" width="600">

### Adding a Deck to AnkiCollab

Inside of Anki, go to the toolbar, and click `AnkiCollab → Publish New Deck`. If you can't see this option, you need to log in first (`AnkiCollab → Login`).

![AnkiCollab Dropdown bar](https://i.imgur.com/CsMaZnq.png)

Select the deck you want to upload. Only top-level decks can be selected, their subdecks are included automatically. Then confirm that you are allowed to share the content and agree to the Terms of Service and the Privacy Policy. The deck will be published under the account you are logged in with.

<img src="https://i.imgur.com/3z4jR69.png" alt="A pop up window from AnkiCollab waiting for the user to choose which deck to publish" width="500">

After clicking **Publish Deck**, you need to confirm the publication. If your deck contains images or audio, you will then be asked if you want to upload the media files, choose **Yes** to make them available to your subscribers. After that, you will be able to see your deck under [Manage Decks](https://www.ankicollab.com/ManageDecks).

![A blue arrow pointing to the title of a deck on the AnkiCollab website.](https://i.imgur.com/dSahhBI.png)

Click on the deck and you can see the deck settings as well as the **subscription key**.

![A blue arrow pointing to the subscription key of a deck on the AnkiCollab website.](https://i.imgur.com/lMgbAyS.png)

Congratulations! The deck is ready to be shared with users. All they need is the subscription key and an account of their own.

Users are prompted to log in after they download the Addon, and are linked to the sign-up page if they haven't created an account yet.

Please note that your newly published Deck is set to `Unlisted` and `New Notetype uploads` are disallowed. You can uncheck the first option to make the deck visible under [Explore Decks](https://www.ankicollab.com/decks). Press `Save all Changes` afterwards.

Also, if your uploaded deck is large, it will be automatically cached after 24 hours. This significantly improves download speed for users (including media) once the 24-hour period has passed. Note that downloading a new deck within the first 24 hours will be slower.

![Public checkbox and NoteType Checkbox](https://i.imgur.com/T0s0N2A.png)


### Media Support
Since early 2025, AnkiCollab hosts its own Media Server supported by [Ankizin](https://www.ankizin.de/).

You can share media files that are in the cards you publish without setting up anything, media files are checked and uploaded automatically when you submit a suggestion.
AnkiCollab checks the media files attached to the cards you suggest and uploads those that are missing on the server, subscribers automatically download new files when they check for new content.

Files are not uploaded if one of the following applies:

- The file is too big (optimized size is > 10 MB)
- The file format is not supported (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".tif", ".tiff", ".mp3", ".ogg", ".oga" are the supported formats)

Images larger than 100 KB will be converted into .webp format to minimize storage usage, invalid file names will automatically be renamed. The cards in your collection are updated accordingly.

Scripts, stylesheets and fonts that are used by a notetype are handled differently, see the [FAQ](faq.md#maintainer).

Since the media download takes longer than the rest of the update process, it will continue in the background while users can use anki normally, a small bar on the top right will show the download progress.
Please note that you are liable for the content you distribute, so make sure to only use your own material or get permission from the rights holder.

To bulk upload media files, you can also click the gear icon next to your deck and select AnkiCollab → Upload Missing Media

<img src="https://i.imgur.com/kijdL1t.png" alt="bulk upload media option with blue arrow, dark mode" width="400"/><br>

Your subscribers can pull missing media files by using "Download Missing Media" in the same menu.

### Add notes and subdecks
If you happen to want to add more notes, just select them in your browser (press B on the main Anki page), hit right click and select `AnkiCollab: Bulk suggest notes`. You can select between 2 and 2,000 notes at a time. For a single note, use the AnkiCollab button in the editor. You can then review them on the site (if you haven't turned on [auto approve changes](#auto-approve-changes)).

![Bulk suggest notes option in the context menu of the browser](https://i.imgur.com/tV2tOga.png)

If you want to add some subdecks to the deck (keep in mind that once added they can't be removed for now), create the subdeck inside your published deck in Anki and add your notes to it. Then click on the new subdeck on the left of the *Browse* window, select all of its notes and choose `AnkiCollab: Bulk suggest notes` as described above. The new subdeck will be created on AnkiCollab together with the notes. Empty subdecks are not uploaded.

If you want to block new note types and/or subdecks to be added to your deck, you can do so by going to the __Manage Decks__ tab on the AnkiCollab website, select your deck and choose `Disable new subdeck creation` and/or `Disallow new notetype uploads`. The latter is enabled by default. Both options also apply to you and your maintainers.

![Deck Management Options](https://i.imgur.com/RMKAQva.png)

### Edit Notetypes

Changes to the styling or the card templates of a notetype are made on the website, not in Anki. Go to the __Manage Decks__ tab, select the notetype in the **Notetypes** table below your decks, edit it and press `Save all changes`. Here, you can also protect fields from being updated, for example a field for personal notes.

Only the account hosting the deck can edit notetypes. If you want to allow your subscribers to add their own styling, see the [FAQ](faq.md#maintainer).

## Handling Suggestions

As a maintainer, you are responsible for accepting or declining changes. There are multiple types, and we'll cover them all here.

### Content Changes
All the different possible changes are handled the same way. Someone (or you) may submit a change — fixing typos, updating content, formatting, changing tags, or something else. You'll go to the `Review Changes` page on AnkiCollab and accept or decline them.

Let's use a sample card from the ultimate geography deck:

This note has a mistake — the capital of Sweden is Stockholm, not Oslo. A good contributor corrects the card and suggests the change.

![A flashcard from the UG deck for sweden with "Oslo" in capital field"](https://i.imgur.com/MmlS4Zc.png)

After correcting the content, users need to press the `AC: Suggest changes` Button:

![The corrected Flashcard with Stockholm - Blue Arrow to AnkiCollab Button](https://i.imgur.com/WJKzooV.png)

The `Suggest Changes` window will appear and the user is prompted to select the type of change and can add further details.

![The corrected Flashcard with Stockholm - PopUp open](https://i.imgur.com/qcSpLHa.png)

After pressing `Submit`, the **Review Changes** tab on [AnkiCollab.com](https://ankicollab.com/) will show the open suggestion. This tab contains all open suggestions for all your published decks and those you have maintainer access to:

![A blue arrow pointing to Review Changes on AnkiCollab.com](https://i.imgur.com/IBcJ7bK.png)

Here, we see the open suggestion that was made involving a content error.

When you select the suggestion, you'll see a preview of what content the field had before the change and what changes are suggested, supported by color coding on the right-hand side. You can `Approve` or `Reject` it directly, or click `View full suggestion` for more details.

![The suggested change with the old content on the left and the new content on the right](https://i.imgur.com/nPcTCT8.png)

If you'd like to see the rest of the fields for context, open `Reviewed Fields` below the changes, or click on the number of the note:

<img src="https://i.imgur.com/OFlKxBv.png" alt="Full review page" width="600">

On the page of the full suggestion, click `Accept & Merge` for suggestions you want to keep or `Decline` to reject them. When you decline a suggestion, you can either leave feedback for the author or decline it silently. If a suggestion is almost right, click `Edit` to adjust it before accepting it.

If a suggestion contains multiple notes, you can use `Accept All` and `Decline All`, or select individual notes and handle only those.

After that, you're good to go!

### Tag Changes
Tag changes are handled the same way, any user can make changes to tags and use the suggest feature. Maintainers can remove individual tag changes they don't want from a suggestion before accepting the rest. With `Edit Tags`, you can also add or remove tags yourself.

### Card Deletion

Cards in your deck can be removed by using the **AnkiCollab: Request note removal** option just below the *Bulk suggest notes* feature in the browser. You will also be asked if you want to delete the notes from your own collection.

<img src="https://i.imgur.com/lftYyBT.png" alt="RemoveNoteRequest in Browser - White Arrow" width="700">

Removal requests disregard the Auto Approve Changes feature, they always require approval on the Website to prevent accidental removal of content. Once a removal is accepted, your subscribers can decide whether they want to keep or delete the notes in their collection.

## Auto Approve Changes

For convenience, you can let the system auto approve changes you (or other maintainers) make. Whenever you suggest a change or a new note, tick "Approve automatically (maintainers only)" in the dialog. This applies to that suggestion only.

Once you're logged in, click `AnkiCollab → Settings`. You can also open the same window by clicking `AnkiCollab → Manage Subscriptions` and then `Global Settings`:

![Manage Subscriptions - Arrow on Global Settings](https://i.imgur.com/Q8tYvQP.png)

Check the `Auto-approve changes (maintainer only)` option and press `Save Settings`.

![Auto Approve Checkbox - Blue Arrow](https://i.imgur.com/oshaYaB.png)

Your changes are then published immediately, without a review on the website and without asking you for the type of change. On decks you don't maintain, your suggestions still need to be reviewed, but you won't be asked for the type of change either. Turn the option off if you want to add an explanation to them.

As mentioned above, Card deletion requests are always required to be reviewed on the Website.

## Credits

This guide was originally written by Andre, whose work and dedication turned it into a resource many can rely on.

A special thanks also goes to Mo, for his key role in AnkiCollab. His bug reports, feature ideas, and updates to this guide have been essential to its growth and improvement, and his steady involvement continues to shape the project’s direction.
