from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("backend", "0032_merge_audio_visualization")]
    operations = [
        migrations.AddIndex(
            model_name="video",
            index=models.Index(fields=["owner", "-date", "id"], name="video_owner_date_id_idx"),
        ),
    ]
