var pics = [

{
    url: "/xcaptcha/i/478be31a814b/7pD6B.png",
        val: "2e2a7a762f84"
},

{
    url: "/xcaptcha/i/478be31a814b/5AdxA.png",
        val: "98388dc7687b"
},

{
    url: "/xcaptcha/i/478be31a814b/mprJp.png",
        val: "041cc5c8dc37"
},

{
    url: "/xcaptcha/i/478be31a814b/oL8GB.png",
        val: "d3b86716e24e"
},

{
    url: "/xcaptcha/i/478be31a814b/gB2lp.png",
        val: "1bec864c00de"
},

{
    url: "/xcaptcha/i/478be31a814b/ZB51B.png",
        val: "478839e734d0"
},

{
    url: "/xcaptcha/i/478be31a814b/8LegA.png",
        val: "0245f9c3343a"
},

{
    url: "/xcaptcha/i/478be31a814b/epEwB.png",
        val: "c5d45f251690"
},

{
    url: "/xcaptcha/i/478be31a814b/XLgeA.png",
        val: "fe22a267991f"
},

{
    url: "/xcaptcha/i/478be31a814b/JLVNL.png",
        val: "51c74bf98e5e"
},

{
    url: "/xcaptcha/i/478be31a814b/bpnNp.png",
        val: "eace24537044"
},

{
    url: "/xcaptcha/i/478be31a814b/kAvQp.png",
        val: "06c62b8edb68"
},

]
var per_row = parseInt("4");

$(document).ready(function () {
    if (document.createStyleSheet){
        document.createStyleSheet("/xcaptcha/static/xcaptcha.css");
    }
    else {
        $("<link>", {
            rel: "stylesheet",
            href: "/xcaptcha/static/xcaptcha.css",
            type: "text/css",
            media: "screen"
        }).appendTo('head');
    }

    var box = $(".g-recaptcha");
    var divider = $("<hr>", {
        style: 'opacity:0;margin:0'
    });

    var example_box = $('<div>', {
        id: 'captcha-example',
    });
    var example_text = $('<p>', {
        html: 'Pick shapes similar to the above',
        class: 'captcha-item'
    });
    var example_pic = $('<img>', {
        src: "/xcaptcha/i/478be31a814b/KpP9A.png",
        class: 'captcha-item',
    });
    example_box.append(example_pic);
    example_box.append(example_text);
    box.append(example_box);


    pics.forEach(function (pic, num) {
        var form_row = $('<div>', {
            class: 'form-row captcha-item',
            id: 'captcha-block'  + num,
            style: 'display:inline-block',
        });
        var label = $('<label>', {
            for: 'captcha-pic' + num,
            class: 'captcha-item',
        });
        var img = $('<img>', {
            src: pic.url,
            class: 'captcha-item',
        });
        var checkbox = $('<input>', {
            type: 'checkbox',
            id: 'captcha-pic' + num,
            name: 'answer[]',
            value: pic.val,
            class: 'captcha-item',
        });
        checkbox.css('display', 'none');

        form_row.append(checkbox);
        label.append(img);
        form_row.append(label);
        box.append(form_row);

        if ((num+1) % per_row == 0 ) {
            box.append(divider.clone());
        }
    });

    $('<button>', {
        type: 'button',
        id: 'captcha-submit',
        html: 'Submit',
        class: 'btn btn-light captcha-item',
    }).appendTo(box);

    $('#captcha-submit,#submit_btn,#loginbtn').click(function (e) {
        e.preventDefault();
        var answer = [];
        $('input[id^="captcha-pic"]').each(function () {
            if ($(this).prop('checked')) {
                answer.push($(this).val())
            }
        });
        $('#g-recaptcha-response').remove();
        $('<textarea>', {
            name: 'g-recaptcha-response',
            id: 'g-recaptcha-response',
            text: '478be31a814b_' + answer.join('-'),
            style: 'display:none'
        }).appendTo(box);

        $('.captcha-item').remove();
        if (window[box.data('callback')]) {
            window[box.data('callback')]();
        }
    });

});