from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("backend", "0031_spatial_result_types"),
        ("backend", "0031_restore_fork_user_defaults"),
    ]

    # Both branches have stored spatial result codes. Keep all of them valid;
    # existing results and visualization exports need no data conversion.
    operations = [
        migrations.AlterField(
            model_name="pluginrunresult",
            name="type",
            field=models.CharField(max_length=2, default="S", choices=[
                ("V", "VIDEO"), ("I", "IMAGES"), ("S", "SCALAR"), ("H", "HIST"),
                ("SH", "SHOTS"), ("R", "RGB_HIST"), ("CL", "CLUSTER"), ("FA", "FACE"),
                ("E", "IMAGE_EMBEDDINGS"), ("BB", "BBOXES"), ("KP", "KEYPOINTS"),
                ("SP", "SPATIAL"), ("B", "TYPE_BBOXES"), ("K", "TYPE_KPSS"),
            ]),
        ),
    ]
