package moe.foss.onigiri;

import javax.xml.parsers.DocumentBuilderFactory;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.NamedNodeMap;
import org.w3c.dom.Node;
import org.w3c.dom.NodeList;

public final class CoolerPolicy {
    private static Element child(Element parent, String tag, String name) {
        for (Node n = parent.getFirstChild(); n != null; n = n.getNextSibling()) {
            if (n instanceof Element && tag.equals(n.getNodeName())) {
                Element e = (Element) n;
                if (!e.hasAttribute("region") && name.equals(e.getAttribute("name"))) {
                    return e;
                }
            }
        }
        return null;
    }

    public static Document apply(Document stock, Document defaults, Document changes) throws Exception {
        Document policy = DocumentBuilderFactory.newInstance().newDocumentBuilder().newDocument();
        Element root = (Element) policy.importNode(stock.getDocumentElement(), true);
        policy.appendChild(root);
        policy.setDocumentURI(stock.getDocumentURI());

        NodeList groups = changes.getDocumentElement().getChildNodes();
        for (int i = 0; i < groups.getLength(); i++) {
            if (!(groups.item(i) instanceof Element)) continue;
            Element group = (Element) groups.item(i);
            String tag = group.getTagName();
            String name = group.getAttribute("name");
            Element parent = child(root, tag + "s", "");
            Element target = child(parent, tag, name);
            if (target == null && ("Dex".equals(name) || "MultiWindow".equals(name))) {
                Element scenarios = child(defaults.getDocumentElement(), "scenarios", "");
                Element fallback = child(scenarios, tag, name);
                if (fallback == null) continue;
                target = (Element) policy.importNode(fallback, true);
                parent.appendChild(target);
            }
            if (target == null && !"AP".equals(name)) continue;
            if (target == null || !"SKIN".equals(target.getAttribute("tempType"))) {
                throw new IllegalArgumentException(name);
            }

            NodeList limits = group.getElementsByTagName("limiter");
            for (int j = 0; j < limits.getLength(); j++) {
                Element limit = (Element) limits.item(j);
                String key = limit.getAttribute("name");
                Element dest = child(target, "limiter", key);
                if (dest == null && !"AP".equals(name)) continue;
                if (dest == null || (limit.hasAttribute("min") && !"1".equals(dest.getAttribute("multistage")))) {
                    throw new IllegalArgumentException(name + "/" + key);
                }
                if (!limit.hasAttribute("min") && !limit.hasAttribute("value")
                        && dest.getAttribute("value").split(":").length != limit.getAttribute("temp").split(":").length) {
                    continue;
                }
                NamedNodeMap attrs = limit.getAttributes();
                for (int k = 0; k < attrs.getLength(); k++) {
                    Node attr = attrs.item(k);
                    dest.setAttribute(attr.getNodeName(), attr.getNodeValue());
                }
            }
        }
        return policy;
    }
}
